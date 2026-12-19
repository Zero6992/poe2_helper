# SPDX-License-Identifier: GPL-3.0-only
"""Shared, local Trade2 budget. Every process reserves before doing any I/O."""

from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from datetime import datetime
from email.utils import parsedate_to_datetime

from ..runtime import state_dir


class TradeError(RuntimeError):
    """Request-level trade failure (exit 1)."""


class RateLimitedError(TradeError):
    """The local budget or the server requested a pause."""


class OfflineMiss(TradeError):
    """No matching saved data. Never fall back to live trade in offline mode."""


HISTORY = 6 * 3600
FRESH = 60
# Deliberately below observed limits. These are local spending limits, not
# promises about server capacity. Use every window, including the long one.
BUDGET = {
    "search": ((2, 10), (7, 60), (15, 300), (300, HISTORY)),
    "fetch": ((5, 4), (8, 12), (25, 300), (500, HISTORY)),
}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS requests(
    id INTEGER PRIMARY KEY, route TEXT NOT NULL, at REAL NOT NULL,
    pending_until REAL NOT NULL DEFAULT 0, status INTEGER
);
CREATE INDEX IF NOT EXISTS by_route ON requests(route, at);
CREATE TABLE IF NOT EXISTS policies(route TEXT PRIMARY KEY, policy TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pauses(
    scope TEXT PRIMARY KEY, until REAL NOT NULL, reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots(
    key TEXT PRIMARY KEY, at REAL NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS by_age ON snapshots(at);
"""


def _triples(value: str):
    for part in value.split(","):
        match = re.fullmatch(r"(\d{1,10}):(\d{1,10}):(\d{1,10})", part.strip())
        if match:
            yield tuple(map(int, match.groups()))


def _retry(value: str, now: float) -> float:
    if re.fullmatch(r"\d{1,10}", value):
        return int(value)
    try:
        return max(0, parsedate_to_datetime(value).timestamp() - now)
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


def _pause(db, scope, until, reason):
    db.execute(
        """INSERT INTO pauses VALUES (?,?,?) ON CONFLICT(scope) DO UPDATE SET
           until=excluded.until, reason=excluded.reason WHERE excluded.until>until""",
        (scope, until, reason),
    )


def _observe(db, route, now, status, headers):
    policy = headers.get("X-Rate-Limit-Policy", "").strip().lower()
    if re.fullmatch(r"[a-z0-9._-]{1,80}", policy):
        db.execute("INSERT OR REPLACE INTO policies VALUES (?,?)", (route, policy))
    retry = _retry(headers.get("Retry-After", "").strip(), now)
    near = 0
    for rule in headers.get("X-Rate-Limit-Rules", "").lower().split(","):
        rule = rule.strip()
        if not re.fullmatch(r"[a-z0-9_-]{1,40}", rule):
            continue
        key = "X-Rate-Limit-" + rule
        limits = {period: cap for cap, period, _ in _triples(headers.get(key, ""))}
        for used, period, active in _triples(headers.get(key + "-State", "")):
            retry = max(retry, active)
            cap = limits.get(period)
            # The server sees other clients too. Wait a full window when the
            # combined use approaches the ceiling and the oldest hit is unknown.
            if cap and period and used >= max(1, cap * 3 // 4):
                near = max(near, period)
    if retry or status in (401, 403, 429):
        fallback = 3600 if status == 429 else 300
        delay = retry or fallback
        _pause(db, "*", now + delay + 2, f"HTTP {status} / Retry-After")
    if near:
        _pause(db, route, now + near + 1, "server headroom")
    if 400 <= status < 500:
        n = db.execute(
            "SELECT count(*) FROM requests WHERE at>? AND status BETWEEN 400 AND 499",
            (now - 60,),
        ).fetchone()[0]
        if n >= 2:
            _pause(db, "*", now + 300, "repeated 4xx")


def _check(db, route, now):
    # Apply a previously seen policy to every route known to share it.
    hold = db.execute(
        """SELECT until, reason FROM pauses WHERE until>? AND
           (scope IN ('*',?) OR scope IN
              (SELECT route FROM policies WHERE policy =
               (SELECT policy FROM policies WHERE route=?)))
           ORDER BY until DESC LIMIT 1""",
        (now, route, route),
    ).fetchone()
    until, reason = hold or (now, "")
    rows = db.execute(
        "SELECT at FROM requests WHERE route=? AND at>? ORDER BY at DESC",
        (route, now - HISTORY - 1),
    ).fetchall()
    windows = []
    for cap, period in BUDGET[route]:
        used = sum(t > now - period - 1 for (t,) in rows)
        windows.append({"seconds": period, "used": used, "localCap": cap})
        # If we inherited more than our cap, wait for enough old entries to age out.
        if used >= cap:
            release = rows[cap - 1][0] + period + 1
            if release > until:
                until, reason = release, f"local {cap}/{period}s"
    return until, reason, windows


def _local_time(timestamp):
    return (
        datetime.fromtimestamp(math.ceil(timestamp))
        .astimezone()
        .isoformat(timespec="seconds")
    )


class TradeGuard:
    """One SQLite state file across search, fetch, pricing and active watch rules."""

    def __init__(
        self,
        *,
        now: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        max_wait_sec: float = 30,
        timeout: float = 20,
    ):
        self.now, self.sleep = now, sleep
        self.max_wait_sec = max_wait_sec
        self.lease = max(90, timeout * 4)
        self.path = state_dir() / "trade-guard.sqlite3"
        self._db = None
        self._mutex = threading.Lock()

    @contextmanager
    def transaction(self):
        # A client can also be shared by threads. SQLite coordinates processes.
        with self._mutex:
            if self._db is None:
                self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                if not self.path.exists():
                    self.path.touch(mode=0o600, exist_ok=True)
                self._db = sqlite3.connect(
                    self.path, timeout=10, check_same_thread=False
                )
                self._db.executescript(_SCHEMA)
            with self._db as db:
                db.execute("BEGIN IMMEDIATE")
                now = self.now()
                db.execute(
                    "DELETE FROM requests WHERE at<=? AND pending_until<=?",
                    (now - HISTORY - 1, now),
                )
                db.execute("DELETE FROM pauses WHERE until<=?", (now,))
                db.execute("DELETE FROM snapshots WHERE at<=?", (now - HISTORY,))
                yield db, now

    def close(self):
        with self._mutex:
            if self._db is not None:
                self._db.close()
                self._db = None

    def status(self):
        with self.transaction() as (db, now):
            out = {}
            for route in BUDGET:
                until, reason, windows = _check(db, route, now)
                out[route] = {
                    "waitSeconds": math.ceil(until - now),
                    "earliestLocal": _local_time(until) if reason else None,
                    "reason": reason or None,
                    "windows": windows,
                }
            out["pauses"] = [
                {"scope": scope, "untilLocal": _local_time(until), "reason": reason}
                for scope, until, reason in db.execute(
                    "SELECT scope, until, reason FROM pauses ORDER BY until DESC"
                )
            ]
            out["activeRequests"] = db.execute(
                "SELECT count(*) FROM requests WHERE pending_until>?", (now,)
            ).fetchone()[0]
            out["cachedEntries"] = db.execute(
                "SELECT count(*) FROM snapshots"
            ).fetchone()[0]
            out["notice"] = "僅本機工具的紀錄與安全上限，無法查到瀏覽器的即時剩餘額度。"
            return out

    def reserve(self, route: str, keys: Iterable[str], *, offline=False, fresh=False):
        """Read local hits, then reserve ONE request only if keys remain missing."""
        keys = tuple(keys)
        start = self.now()
        while True:
            with self.transaction() as (db, now):
                hits = {}
                if not fresh or offline:
                    cutoff = now - (HISTORY if offline else FRESH)
                    for key in keys:
                        row = db.execute(
                            "SELECT at, data FROM snapshots WHERE key=? AND at>?",
                            (key, cutoff),
                        ).fetchone()
                        if row:
                            hits[key] = (row[0], json.loads(row[1]))
                if len(hits) == len(keys):
                    return None, hits
                if offline:
                    raise OfflineMiss("離線快取沒有完整結果，未連線查詢市集。")
                # Always fail closed on a global hold, even if a longer local
                # window could mask it or a caller allows an hour-long sleep.
                stop = db.execute(
                    "SELECT until, reason FROM pauses WHERE scope='*'"
                ).fetchone()
                if stop:
                    raise RateLimitedError(
                        f"Trade2 已暫停（{stop[1]}），至少再等 {math.ceil(stop[0] - now)} 秒。"
                    )
                until, reason, _ = _check(db, route, now)
                if until > now:
                    delay = until - now
                elif db.execute(
                    "SELECT 1 FROM requests WHERE pending_until>? LIMIT 1", (now,)
                ).fetchone():
                    delay, reason = 0.2, "in flight"
                else:
                    # Commit the charge BEFORE the HTTP call. No transaction
                    # held during network I/O. A crashed worker still costs one.
                    ticket = db.execute(
                        "INSERT INTO requests(route, at, pending_until) VALUES (?,?,?)",
                        (route, now, now + self.lease),
                    ).lastrowid
                    return ticket, hits
            if now - start + delay > self.max_wait_sec:
                raise RateLimitedError(
                    f"Trade2 本機保護暫停 {route}（{reason}），"
                    f"至少再等 {math.ceil(delay)} 秒。"
                )
            self.sleep(delay)
            if self.now() <= now:
                raise RateLimitedError("Trade2 時鐘未前進，已停止查詢。")

    def finish(self, ticket, response, snapshots):
        with self.transaction() as (db, now):
            status = response.status_code if response is not None else 0
            route = db.execute(
                "SELECT route FROM requests WHERE id=?", (ticket,)
            ).fetchone()[0]
            db.execute(
                "UPDATE requests SET at=?, pending_until=0, status=? WHERE id=?",
                (now, status, ticket),
            )
            if response is not None:
                _observe(db, route, now, status, response.headers)
            else:
                _pause(db, "*", now + 30, "network error")
            if status == 200:
                db.executemany(
                    "INSERT OR REPLACE INTO snapshots VALUES (?,?,?)",
                    [(key, now, json.dumps(val)) for key, val in snapshots.items()],
                )
