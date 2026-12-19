# SPDX-License-Identifier: GPL-3.0-only
"""Opt-in, price-capped Trade2 rules with durable Discord delivery tracking."""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

import httpx

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

from .runtime import state_dir, webhook_file
from .trade.client import RateLimitedError, SessionError, Trade2Client
from .trade.listings import compact_listing
from .trade.market import find_listings, within_budget
from .trade.query import apply_trade_filters


def read_rules(path):
    cfg = tomllib.loads(Path(path).read_text(encoding="utf-8-sig"))
    if set(cfg) - {"interval_seconds", "rules"}:
        raise ValueError("Unknown watchlist setting")
    interval = cfg.get("interval_seconds", 180)
    if type(interval) is not int or interval < 30:
        raise ValueError("interval_seconds must be an integer >= 30")
    rules = cfg.get("rules", [])
    if not isinstance(rules, list) or any(not isinstance(r, dict) for r in rules):
        raise ValueError("Use [[rules]] for each watch rule")
    active, seen = [], set()
    for r in rules:
        if type(r.get("enabled", False)) is not bool:
            raise ValueError("Invalid rule or enabled flag")
        if not r.get("enabled", False):
            continue
        keys = {
            "id",
            "enabled",
            "league",
            "item_name",
            "base_type",
            "category",
            "max_price",
            "currency",
            "stat_min",
        }
        if extra := set(r) - keys:
            raise ValueError(f"Unknown watch rule fields: {sorted(extra)}")
        for k in (
            "id",
            "league",
            "currency",
            *(k for k in ("item_name", "base_type", "category") if k in r),
        ):
            if not isinstance(r.get(k), str) or not r[k].strip():
                raise ValueError(f"Watch rule requires a nonempty {k}")
        if r["id"] in seen:
            raise ValueError(f"Duplicate watch rule: {r['id']}")
        seen.add(r["id"])
        if not any(r.get(k) for k in ("item_name", "base_type", "category")):
            raise ValueError(f"{r['id']}: specify item_name, base_type or category")
        cap = r.get("max_price")
        if type(cap) not in (float, int) or not math.isfinite(cap) or cap <= 0:
            raise ValueError(f"{r['id']}: max_price must be positive and finite")
        stats = r.get("stat_min", {})
        if not isinstance(stats, dict) or any(
            not k or type(v) not in (float, int) or not math.isfinite(v)
            for k, v in stats.items()
        ):
            raise ValueError(
                f"{r['id']}: stat_min must map Trade2 stat IDs to numeric minimums"
            )
        active.append(r)
    return interval, active


def rule_query(rule):
    query = {}
    if "item_name" in rule:
        query["name"] = rule["item_name"]
    if "base_type" in rule:
        query["type"] = rule["base_type"]
    if "category" in rule:
        query["filters"] = {
            "type_filters": {"filters": {"category": {"option": rule["category"]}}}
        }
    stats = [
        {"id": k, "value": {"min": v}} for k, v in rule.get("stat_min", {}).items()
    ]
    query["stats"] = [{"type": "and", "filters": stats}] if stats else []
    return apply_trade_filters(
        {"query": query, "sort": {"indexed": "desc"}},
        budget=rule["max_price"],
        currency=rule["currency"],
    )


class DiscordRateLimit(RuntimeError):
    def __init__(self, delay):
        self.delay = delay if math.isfinite(delay) and delay > 0 else 60
        super().__init__(f"Discord rate limited; retry in {self.delay:g}s")


def discord_sender():
    url = os.getenv("POB2_DISCORD_WEBHOOK") or (
        webhook_file().read_text().strip() if webhook_file().is_file() else ""
    )
    if not re.fullmatch(
        r"https://discord\.com/api/webhooks/[0-9]+/[A-Za-z0-9_-]+", url
    ):
        raise ValueError(
            "Configure POB2_DISCORD_WEBHOOK or the private discord-webhook file."
        )

    def send(content):
        try:
            res = httpx.post(
                url,
                params={"wait": "true"},
                timeout=15,
                json={"content": content, "allowed_mentions": {"parse": []}},
            )
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Discord connection failed ({type(exc).__name__})"
            ) from None
        if not res.is_success:
            delay = res.headers.get("retry-after", "")
            if res.status_code == 429:
                try:
                    wait = float(delay or res.json()["retry_after"])
                except (KeyError, TypeError, ValueError):
                    wait = 60
                raise DiscordRateLimit(wait)
            raise RuntimeError(
                f"Discord HTTP {res.status_code}; notification is pending"
            )

    return send


def scan_rule(client, db, rule, send):
    url, entries = find_listings(client, rule["league"], rule_query(rule), 20)
    for entry in entries:
        row = compact_listing(entry)
        item = entry.get("item") or {}
        if rule.get("item_name") and item.get("name") != rule["item_name"]:
            continue
        if rule.get("base_type") and rule["base_type"] not in (
            item.get("typeLine"),
            item.get("baseType"),
        ):
            continue
        if not row.id or not within_budget(row, rule["currency"], rule["max_price"]):
            continue
        key = (rule["league"], row.id)
        # A second watcher waits until the first delivery succeeds or rolls back.
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM sent WHERE league=? AND listing=?", key
            ).fetchone():
                continue
            message = (
                f"PoE2 低價裝備 · {rule['id']} · {rule['league']}\n{row.name}\n"
                f"{row.price_amount:g} {row.price_currency}（上限 {rule['max_price']:g}）\n"
                f"刊登 ID {row.id}\n{url}"
            )
            send(message[:2000])
            db.execute("INSERT INTO sent(league, listing) VALUES (?,?)", key)


def scan_config(client, path):
    interval, rules = read_rules(path)
    report = {"enabled": len(rules), "sent": 0, "errors": []}
    if not rules:
        return report, interval
    send = discord_sender()
    state_dir().mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(state_dir() / "watch.sqlite3", timeout=35)) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS sent (league TEXT, listing TEXT, PRIMARY KEY(league,listing))"
        )
        for rule in rules:
            try:
                scan_rule(client, db, rule, send)
            except (RuntimeError, sqlite3.Error) as exc:
                report["errors"].append(f"{rule['id']}: {exc}")
                if isinstance(exc, DiscordRateLimit):
                    interval = max(interval, exc.delay)
                    break
                if isinstance(exc, (RateLimitedError, SessionError)):
                    break
        report["sent"] = db.total_changes
    return report, interval


def watch(path, once):
    # Notifications must never be sent from a cached snapshot.
    with Trade2Client(fresh=True) as client:
        if client.offline:
            raise ValueError("離線模式不執行即時監看或傳送通知。")
        while True:
            try:
                report, interval = scan_config(client, path)
            except (OSError, ValueError, sqlite3.Error) as exc:
                if once:
                    raise
                # Editors may write a partial file mid-cycle. Never reuse stale rules.
                report, interval = {"sent": 0, "errors": [str(exc)]}, 30
            if once:
                return report
            print(json.dumps(report, ensure_ascii=False), file=sys.stderr, flush=True)
            time.sleep(interval)
