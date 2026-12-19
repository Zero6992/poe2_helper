# SPDX-License-Identifier: GPL-3.0-only
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from poe2.__main__ import parse_args, run
from poe2.build import read_build
from poe2.engine import open_engine
from poe2.runtime import verify_manifest
from poe2.trade.client import RateLimitedError, Trade2Client
from poe2.trade.market import recommend
from poe2.watch import discord_sender, read_rules, watch

FIXTURE = Path(__file__).parent / "fixtures/witch.xml"
SAMPLE_RULE = """[[rules]]
id = "test-ring"
enabled = true
league = "Standard"
base_type = "Gold Ring"
max_price = 5
currency = "exalted"
"""
RING_TEXT = "Rarity: Rare\nTest Ring\nGold Ring\nImplicits: 0\n+90 to maximum Life"


def listing(
    item_id, *, price=5, currency="exalted", mod="+90 to maximum Life", base="Gold Ring"
):
    return {
        "id": item_id,
        "item": {
            "typeLine": base,
            "baseType": base,
            "name": "Test Ring",
            "rarity": "Rare",
            "explicitMods": [mod] if mod else [],
        },
        "listing": {"price": {"amount": price, "currency": currency}},
    }


class TradeServer:
    def __init__(self, *entries):
        self.entries = entries
        self.queries = []
        self.time = 1000.0

    def reply(self, req):
        assert req.url.host == "www.pathofexile.com"
        if req.method == "POST":
            assert req.url.path == "/api/trade2/search/poe2/Standard"
            self.queries.append(json.loads(req.content))
            return httpx.Response(
                200, json={"id": "abc", "result": [e["id"] for e in self.entries]}
            )
        assert req.url.path.startswith("/api/trade2/fetch/")
        assert req.url.params["query"] == "abc"
        return httpx.Response(200, json={"result": self.entries})

    def client(self, **kwargs):
        self.time += 180
        return Trade2Client(
            transport=httpx.MockTransport(self.reply),
            cookie="",
            now=lambda: self.time,
            **kwargs,
        )


class BuildTests(unittest.TestCase):
    def test_engine_manifest_rejects_invalid_signature(self):
        import base64

        with self.assertRaisesRegex(ValueError, "signature"):
            verify_manifest(b"manifest", base64.b64encode(bytes(64)))

    def test_trial_export_reload_and_source_preservation(self):
        source = FIXTURE.read_bytes()
        with tempfile.TemporaryDirectory() as d:
            ring = Path(d, "ring.txt")
            ring.write_text(RING_TEXT, encoding="utf-8")
            for ext in ("xml", "txt"):
                out = Path(d, f"adjusted.{ext}")
                trial = run(
                    parse_args(
                        [
                            "simulate",
                            str(FIXTURE),
                            "--level",
                            "80",
                            "--equip",
                            "Ring 1",
                            str(ring),
                            "--gem-level",
                            "1",
                            "1",
                            "18",
                            "--config",
                            "conditionLowLife=true",
                            "--out",
                            str(out),
                        ]
                    )
                )
                loaded = run(parse_args(["analyze", str(out)]))
                self.assertEqual(loaded["build"]["level"], 80)
                self.assertEqual(loaded["stats"], trial["after"])
                self.assertGreater(trial["delta"]["Life"], 0)
                self.assertTrue(loaded["findings"])
                self.assertNotEqual(trial["delta"]["CombinedDPS"], 0)
            with self.assertRaises(ValueError):
                run(parse_args(["export", str(FIXTURE), "--out", str(FIXTURE)]))
        self.assertEqual(FIXTURE.read_bytes(), source)

    def test_positive_upgrades_only_on_real_engine(self):
        server = TradeServer(
            listing("upgrade"), listing("same", mod=""), listing("pricey", price=6)
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("poe2.trade.limits.state_dir", return_value=Path(tmp)),
            open_engine() as rpc,
            server.client() as client,
        ):
            rpc("import_code", code=read_build(str(FIXTURE)), mode="replace")
            before = rpc("get_stats")["stats"]["Life"]
            report = recommend(rpc, client, "Ring 1", "Standard", 5, "exalted")
            self.assertEqual(rpc("get_stats")["stats"]["Life"], before)
        self.assertEqual([row["id"] for row in report["upgrades"]], ["upgrade"])
        self.assertGreater(report["upgrades"][0]["ehp_pct"], 0)
        self.assertEqual(report["evaluated"], 2)
        self.assertEqual(server.queries[0]["query"]["stats"][0]["type"], "count")

    def test_reject_poe1(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "old.xml")
            p.write_text("<PathOfBuilding><Build/></PathOfBuilding>")
            with self.assertRaisesRegex(ValueError, "PoE2"):
                read_build(str(p))


class WatchTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        state = Path(d.name)
        self.rules = state / "rules.toml"
        self.env = patch.dict(
            os.environ,
            {
                "POB2_BUILD_DIR": str(state),
                "POB2_DISCORD_WEBHOOK": "https://discord.com/api/webhooks/100/fake-test",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_example_watchlist_is_disabled(self):
        example = Path(__file__).resolve().parents[1] / "watchlist.example.toml"
        _, active = read_rules(example)
        self.assertEqual(active, [])

    def test_rules_require_an_array_of_tables(self):
        for content in ("[rules]\nenabled = false", 'rules = ["test-ring"]'):
            with self.subTest(content=content):
                self.rules.write_text(content, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "watch rule"):
                    read_rules(self.rules)

    def test_only_enabled_exact_price_dedup_and_retry(self):
        self.rules.write_text(
            SAMPLE_RULE
            + '\n[rules.stat_min]\n"explicit.stat_test" = 60\n'
            + SAMPLE_RULE.replace("test-ring", "disabled").replace("true", "false")
        )
        server = TradeServer(
            listing("hit"),
            listing("wrongcurrency", currency="divine"),
            listing("over", price=6),
            listing("wrongbase", base="Iron Ring"),
        )
        sent = []

        def deliver(url, **kwargs):
            self.assertEqual(kwargs["params"], {"wait": "true"})
            self.assertEqual(kwargs["json"]["allowed_mentions"]["parse"], [])
            sent.append(kwargs["json"]["content"])
            return httpx.Response(503 if len(sent) == 1 else 200)

        with (
            patch("poe2.watch.Trade2Client", server.client),
            patch("poe2.watch.httpx.post", deliver),
        ):
            first = watch(self.rules, once=True)
            self.assertTrue(first["errors"])
            self.assertEqual(first["sent"], 0)
            self.assertEqual(
                watch(self.rules, once=True), {"enabled": 1, "sent": 1, "errors": []}
            )
            self.assertEqual(watch(self.rules, once=True)["sent"], 0)
        self.assertEqual(len(sent), 2)
        self.assertIn("刊登 ID hit", sent[-1])
        self.assertIn(
            "https://www.pathofexile.com/trade2/search/poe2/Standard/abc", sent[-1]
        )
        self.assertEqual(len(server.queries), 3)
        self.assertEqual(server.queries[0]["sort"], {"indexed": "desc"})
        body = server.queries[0]["query"]
        self.assertEqual(body["status"], {"option": "securable"})
        self.assertEqual(body["stats"][0]["filters"][0]["value"], {"min": 60})
        self.assertEqual(
            body["filters"]["trade_filters"]["filters"]["price"],
            {"option": "exalted", "max": 5},
        )

    def test_empty_and_invalid_rules_do_no_search(self):
        server = TradeServer()
        with (
            patch("poe2.watch.Trade2Client", server.client),
            patch("poe2.watch.discord_sender") as notify,
        ):
            self.rules.write_text(SAMPLE_RULE.replace("true", "false"))
            self.assertEqual(watch(self.rules, once=True)["enabled"], 0)
            self.rules.write_text(SAMPLE_RULE.replace('base_type = "Gold Ring"', ""))
            with self.assertRaises(ValueError):
                watch(self.rules, once=True)
            notify.assert_not_called()
        self.assertFalse(server.queries)

    def test_partial_delivery_and_live_config_recovery(self):
        server = TradeServer(listing("first"), listing("second"))
        self.rules.write_text("[[rules")
        reports = []

        def finish_cycle(delay):
            if not reports:
                self.assertEqual(delay, 30)
                self.rules.write_text(SAMPLE_RULE)
                reports.append("repaired")
            else:
                raise KeyboardInterrupt

        with (
            patch("poe2.watch.Trade2Client", server.client),
            patch("poe2.watch.time.sleep", finish_cycle),
            patch("poe2.watch.discord_sender") as sender,
            patch("sys.stderr.write") as output,
        ):
            sender.return_value.side_effect = [None, RuntimeError("offline")]
            with self.assertRaises(KeyboardInterrupt):
                watch(self.rules, once=False)
            reports = [
                json.loads(c.args[0])
                for c in output.call_args_list
                if c.args[0].startswith("{")
            ]
            self.assertEqual([r["sent"] for r in reports], [0, 1])
            self.assertTrue(reports[1]["errors"])
            sender.return_value.side_effect = None
            self.assertEqual(watch(self.rules, once=True)["sent"], 1)
        self.assertEqual(len(server.queries), 2)

    def test_webhook_failure_does_not_disclose_url(self):
        with (
            patch(
                "poe2.watch.httpx.post",
                side_effect=httpx.ConnectError(os.environ["POB2_DISCORD_WEBHOOK"]),
            ),
            self.assertRaises(RuntimeError) as exc,
        ):
            discord_sender()("test")
        self.assertNotIn("webhooks", str(exc.exception))

    def test_retry_after_blocks_following_queries(self):
        requests = []

        def limited(req):
            requests.append(req)
            return httpx.Response(429, headers={"Retry-After": "90"})

        with Trade2Client(
            transport=httpx.MockTransport(limited), now=lambda: 1, cookie=""
        ) as client:
            for _ in range(2):
                with self.assertRaises(RateLimitedError):
                    client.search("Standard", {"query": {}})
        self.assertEqual(len(requests), 1)
