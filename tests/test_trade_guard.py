# SPDX-License-Identifier: GPL-3.0-only
"""All Trade2 traffic here uses a mock and temporary, isolated state."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

import httpx

from poe2.__main__ import parse_args, run
from poe2.trade.client import RateLimitedError, SessionError, Trade2Client, TradeError
from poe2.trade.limits import HISTORY, OfflineMiss
from poe2.trade.pricing.estimator import Exclusions
from poe2.watch import watch


class TradeGuardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for mock in (
            patch("poe2.trade.limits.state_dir", return_value=self.root),
            patch.dict(
                os.environ,
                {"POB2_TRADE_OFFLINE": "", "POB2_POESESSID": "", "POB2_POE_COOKIE": ""},
            ),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.now = 1_860_000_000.0
        self.calls = []
        self.headers = {}
        self.status = 200

    def tick(self, delay):
        self.now += delay

    def server(self, req):
        self.calls.append((req.method, req.url.path.split("/")[-1]))
        if req.method == "POST":
            result = {"id": "ABC", "result": ["A", "B"], "total": 2}
        else:
            ids = self.calls[-1][1].split(",")
            result = {
                "result": [
                    {
                        "id": i,
                        "item": {
                            "id": "item" + i,
                            "typeLine": "Gold Ring",
                            "rarity": "Rare",
                            "explicitMods": ["+90 to maximum Life"],
                        },
                        "listing": {
                            "price": {"amount": 3, "currency": "divine"},
                            "account": {"name": "Tester#0123"},
                            "whisper_token": "do-not-save-this",
                            "hideout_token": "secret-buy",
                        },
                    }
                    for i in ids
                ]
            }
        return httpx.Response(self.status, headers=self.headers, json=result)

    def client(self, handler=None, *, cookie="", wait=0, **kwargs):
        return Trade2Client(
            transport=httpx.MockTransport(handler or self.server),
            cookie=cookie,
            now=lambda: self.now,
            sleep=self.tick,
            max_wait_sec=wait,
            **kwargs,
        )

    def test_retry_after_blocks_both_routes_sessions_and_restarts(self):
        self.headers = {"Retry-After": "3600"}
        self.status = 429
        with self.client() as first, self.assertRaisesRegex(RateLimitedError, "429"):
            first.search("Standard", {})
        self.status = 200
        self.headers = {}
        self.tick(3599)
        with self.client(cookie="sessionB", wait=600) as second:
            with self.assertRaises(RateLimitedError):
                second.fetch(["A"], "ABC")
            with self.assertRaises(RateLimitedError):
                second.search("Standard", {})
            self.assertEqual(second.limiter.status()["fetch"]["waitSeconds"], 3)
        self.assertEqual(len(self.calls), 1)
        self.tick(4)
        with self.client() as third:
            self.assertEqual(third.search("Standard", {})["total"], 2)

    def test_missing_retry_header_is_conservative(self):
        self.status = 429
        with self.client() as client:
            with self.assertRaises(RateLimitedError):
                client.fetch(["A"], "ABC")
            self.assertGreaterEqual(
                client.limiter.status()["search"]["waitSeconds"], 3600
            )

    def test_retry_http_date_and_larger_active_state(self):
        end = datetime.fromtimestamp(self.now + 30, timezone.utc)
        self.headers = {
            "Retry-After": format_datetime(end, usegmt=True),
            "X-Rate-Limit-Rules": "Account, Ip",
            "X-Rate-Limit-Ip-State": "bad, 1:12:75",
        }
        self.status = 429
        with self.client() as client:
            with self.assertRaises(RateLimitedError):
                client.search("Test", {})
            self.assertEqual(client.limiter.status()["fetch"]["waitSeconds"], 77)

    def test_shared_server_policy_reordered_windows_and_account_rule(self):
        self.headers = {"X-Rate-Limit-Policy": "same-trade-policy"}
        with self.client() as client:
            client.fetch(["A"], "ABC")
            self.headers.update(
                {
                    "X-Rate-Limit-Rules": "ip, Account",
                    "X-Rate-Limit-IP": "600:21600:3600,5:10:60",
                    "X-Rate-Limit-IP-State": "1:10:0,420:21600:0",
                    "X-Rate-Limit-Account": "20:300:90,broken",
                    "X-Rate-Limit-Account-State": "15:300:0",
                }
            )
            client.search("Std", {})
        with self.client() as client:
            self.assertEqual(client.limiter.status()["fetch"]["waitSeconds"], 301)
            with self.assertRaises(RateLimitedError):
                client.fetch(["B"], "ABC")
            self.assertEqual(client.fetch(["A"], "ABC")[0]["id"], "A")
        self.assertEqual(len(self.calls), 2)

    def test_browser_usage_in_headers_preempts_next_request(self):
        self.headers = {
            "X-Rate-Limit-Rules": "ip",
            "X-Rate-Limit-Ip": "5:10:60,600:21600:3600",
            "X-Rate-Limit-Ip-State": "1:10:0,450:21600:0",
        }
        with self.client() as client:
            client.search("Std", {})
            self.assertGreaterEqual(
                client.limiter.status()["search"]["waitSeconds"], HISTORY
            )
            self.assertEqual(client.limiter.status()["fetch"]["waitSeconds"], 0)

    def test_restart_preserves_short_window_and_local_wait(self):
        for i in range(2):
            with self.client() as client:
                client.search("Standard", {"query": {"name": str(i)}})
        start = self.now
        with self.client() as client, self.assertRaises(RateLimitedError):
            client.search("New League", {})
        with self.client(wait=15) as client:
            client.search("New League", {})
        self.assertEqual(self.now - start, 11)
        self.assertEqual(len(self.calls), 3)

    def test_rolling_six_hour_limit_when_short_windows_are_empty(self):
        with self.client() as client:
            with client.limiter.transaction() as (db, now):
                db.executemany(
                    "INSERT INTO requests(route,at) VALUES ('search',?)",
                    [(now - 5000 - i * 10,) for i in range(301)],
                )
            wait = client.limiter.status()["search"]["waitSeconds"]
            self.assertEqual(wait, HISTORY + 1 - 7990)
            with self.assertRaises(RateLimitedError):
                client.search("Test", {})
            self.assertEqual(len(self.calls), 0)
            self.tick(wait)
            client.search("Test", {})

    def test_parallel_reservations_and_abandoned_ticket(self):
        with self.client() as a, self.client() as b:
            a.limiter.reserve("search", ["q"])
            with self.assertRaises(RateLimitedError):
                b.fetch(["A"], "ABC")
            self.assertEqual(b.limiter.status()["activeRequests"], 1)
            self.tick(a.limiter.lease + 1)
            b.fetch(["A"], "ABC")
            self.assertEqual(b.limiter.status()["search"]["windows"][-1]["used"], 1)
            self.assertEqual(b.limiter.status()["activeRequests"], 0)
        self.assertEqual(self.calls, [("GET", "A")])

    def test_offline_misses_never_fall_back_to_http(self):
        with self.client(offline=True) as c:
            with self.assertRaises(OfflineMiss):
                c.search("Test", {})
            with self.assertRaises(OfflineMiss):
                c.fetch(["A"], "ABC")
            self.assertEqual(c.usage()["liveRequests"], 0)
        with patch.dict(os.environ, {"POB2_TRADE_OFFLINE": "1"}):
            with self.client() as c, self.assertRaises(OfflineMiss):
                c.fetch(["A"], "ABC")
            with patch("poe2.watch.discord_sender") as webhook:
                with self.assertRaises(ValueError):
                    watch(self.root / "not-needed.toml", True)
                webhook.assert_not_called()
        self.assertFalse(self.calls)

    def test_cross_query_cache_batches_missing_only_and_retains_self_filter(self):
        cookie = "POESESSID=sample-secret-session"
        with self.client(cookie=cookie) as c:
            c.search("Test", {"query": {"name": "q", "type": "ring"}})
            c.fetch(["A", "B"], "ABC")
            saved = c.limiter.path
        with self.client(cookie=cookie) as c:
            c.search("Test", {"query": {"type": "ring", "name": "q"}})
            entries = c.fetch(["B", "C", "A", "A"], "NEW")
            self.assertEqual([e["id"] for e in entries], ["B", "C", "A"])
            self.assertTrue(Exclusions("tester#0123", []).own(entries[0]))
            self.assertTrue(Exclusions(None, ["itemB"]).own(entries[0]))
            self.assertFalse(Exclusions("tester#4567", []).own(entries[0]))
            self.assertEqual(c.usage()["cachedEntries"], 3)
            self.assertEqual(c.usage()["liveRequests"], 1)
        self.assertEqual(self.calls, [("POST", "Test"), ("GET", "A,B"), ("GET", "C")])
        for secret in [b"sample-secret-session", b"do-not-save-this", b"secret-buy"]:
            self.assertNotIn(secret, saved.read_bytes())
        with (
            self.client(offline=True, cookie="other") as c,
            self.assertRaises(OfflineMiss),
        ):
            c.fetch(["A"], "ABC")

    def test_25_unique_entries_cost_three_batches_but_zero_on_replay(self):
        ids = [str(i) for i in range(25)]
        with self.client() as client:
            self.assertEqual(len(client.fetch(ids, "one")), 25)
        self.tick(65)
        with self.client(offline=True) as client:
            self.assertEqual(len(client.fetch(ids, "two")), 25)
            with self.assertRaises(OfflineMiss):
                client.fetch(ids + ["absent"], "two")
        self.assertEqual(len(self.calls), 3)
        self.tick(HISTORY)
        with self.client(offline=True) as client, self.assertRaises(OfflineMiss):
            client.fetch(ids, "two")
        self.assertEqual(len(self.calls), 3)

    def test_fresh_watch_and_expired_results_are_never_silently_reused(self):
        with self.client() as c:
            c.fetch(["A"], "one")
            c.fetch(["A"], "one")
            self.tick(61)
            c.fetch(["A"], "one")
        with self.client(fresh=True) as c:
            c.fetch(["A"], "one")
        self.assertEqual(len(self.calls), 3)

    def test_invalid_response_or_http_failure_releases_reservation(self):
        def fail(_):
            raise httpx.ReadTimeout("private address")

        with self.client(fail) as c:
            with self.assertRaisesRegex(TradeError, "ReadTimeout"):
                c.search("Std", {})
            self.assertEqual(c.limiter.status()["activeRequests"], 0)
        self.tick(31)
        with self.client(lambda r: httpx.Response(200, text="not json")) as c:
            with self.assertRaisesRegex(TradeError, "non-JSON"):
                c.search("Std", {})
            self.assertEqual(c.limiter.status()["cachedEntries"], 0)
            self.assertEqual(c.limiter.status()["activeRequests"], 0)

    def test_bad_login_stops_other_clients(self):
        self.status = 403
        with self.client() as c, self.assertRaises(SessionError):
            c.fetch(["A"], "ABC")
        with self.client() as c, self.assertRaises(RateLimitedError):
            c.search("Std", {})
        self.assertEqual(len(self.calls), 1)

    def test_status_cli_and_offline_cli_no_probes(self):
        with patch.object(
            httpx.Client, "request", side_effect=AssertionError("network")
        ):
            report = run(parse_args(["trade-status"]))
            self.assertEqual(report["search"]["waitSeconds"], 0)
            self.assertEqual(report["cachedEntries"], 0)
            with self.assertRaises(ValueError):
                run(
                    parse_args(
                        [
                            "upgrades",
                            "https://pobb.in/test",
                            "--offline",
                            "--league",
                            "Test",
                            "--budget",
                            "10",
                            "--currency",
                            "divine",
                        ]
                    )
                )
        self.assertNotIn("POESESSID", json.dumps(report))

    def test_corrupt_ledger_fails_closed(self):
        (self.root / "trade-guard.sqlite3").write_bytes(b"invalid sqlite ledger")
        with self.client() as client, self.assertRaises(sqlite3.DatabaseError):
            client.search("Test", {})
        self.assertFalse(self.calls)

    def test_threads_share_a_client_without_holding_lock_over_http(self):
        start = threading.Event()
        finish = threading.Event()

        def slow(req):
            start.set()
            self.assertTrue(finish.wait(timeout=5))
            return self.server(req)

        with self.client(slow) as client, ThreadPoolExecutor(max_workers=2) as pool:
            task = pool.submit(client.search, "Test", {})
            self.assertTrue(start.wait(timeout=5))
            try:
                with self.assertRaises(RateLimitedError):
                    client.fetch(["A"], "ABC")
            finally:
                finish.set()
            self.assertEqual(task.result()["total"], 2)
            self.assertEqual(client.search("Test", {})["total"], 2)
            self.assertEqual(len(self.calls), 1)

    def test_an_independent_interpreter_observes_429(self):
        self.status = 429
        self.headers = {"Retry-After": "3600"}
        with self.client() as c, self.assertRaises(RateLimitedError):
            c.search("Std", {})
        # An independent CLI has a separate Python heap, the same SQLite ledger,
        # and an HTTP transport that would fail the test if called.
        code = """
import httpx, sys
from poe2.trade.client import Trade2Client, RateLimitedError
def reject(req):
    raise AssertionError("unexpected request")
with Trade2Client(cookie="", transport=httpx.MockTransport(reject),
                  now=lambda: float(sys.argv[1]), max_wait_sec=0) as c:
    try:
        c.fetch(["A"], "ABC")
    except RateLimitedError:
        print(c.limiter.status()["fetch"]["waitSeconds"])
"""
        p = subprocess.run(
            [sys.executable, "-c", code, str(self.now + 2)],
            env={**os.environ, "POB2_BUILD_DIR": str(self.root)},
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        self.assertEqual(p.stdout.strip(), "3600")

    def test_repeated_invalid_requests_trip_a_global_pause(self):
        self.status = 400
        with self.client() as c:
            for i in ("one", "two"):
                with self.assertRaisesRegex(TradeError, "400"):
                    c.search(i, {})
        with self.client() as c, self.assertRaisesRegex(RateLimitedError, "4xx"):
            c.fetch(["A"], "ABC")
        self.assertEqual(len(self.calls), 2)

    def test_an_old_local_limit_never_queues_a_global_retry(self):
        self.status, self.headers = 429, {"Retry-After": "60"}
        with self.client(wait=9999) as c:
            with self.assertRaises(RateLimitedError):
                c.fetch(["A"], "ABC")
            with c.limiter.transaction() as (db, now):
                db.executemany(
                    "INSERT INTO requests(route, at) VALUES ('search',?)",
                    [(now - 18500,)] * 300,
                )
            with self.assertRaisesRegex(RateLimitedError, "HTTP 429"):
                c.search("Test", {})
            self.assertEqual(self.now, now)
        self.assertEqual(len(self.calls), 1)
