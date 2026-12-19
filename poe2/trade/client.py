# SPDX-License-Identifier: GPL-3.0-only
"""trade2 search/fetch client honouring GGG rate-limit headers; the session cookie comes only from the environment."""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from urllib.parse import quote

import httpx

from .limits import RateLimitedError, TradeError, TradeGuard
from .query import (
    TRADE2_BASE_URL,
    TRADE2_REALM,
    JsonObj,
    as_obj,
    lock_securable_query,
)
from .redact import redact_secrets

if TYPE_CHECKING:
    from typing import Self

MAX_FETCH_IDS = 10
DEFAULT_MAX_WAIT_SEC = 30.0


class QueryTooComplexError(TradeError):
    """trade2 rejected the query as too complex."""


SESSION_HINT = (
    "trade2 did not accept the session: set or update POB2_POESESSID in the environment with the POESESSID "
    "of a browser currently logged in to pathofexile.com (never pass it on the command line)."
)


class SessionError(TradeError):
    """Missing, expired or invalid trade2 session (weighted searches need a logged-in session)."""


def env_cookie() -> str | None:
    """trade2 session from ``POB2_POE_COOKIE`` (full Cookie header) or ``POB2_POESESSID``; never from argv.

    Same idea as ``pob``'s POESESSID: a logged-in session lets trade2 run weighted-sum searches.
    """
    full = (os.environ.get("POB2_POE_COOKIE") or "").strip()
    if full:
        return full
    sess = (os.environ.get("POB2_POESESSID") or "").strip()
    if not sess:
        return None
    return sess if sess.startswith("POESESSID=") else f"POESESSID={sess}"


def _saved_entry(entry: JsonObj) -> JsonObj:
    """Retain comparison fields and exact owner matching, never whisper/buy tokens."""
    listing = as_obj(entry.get("listing"))
    item = as_obj(entry.get("item"))
    return {
        "id": entry["id"],
        "listing": {
            "account": {"name": as_obj(listing.get("account")).get("name")},
            "price": {
                k: v
                for k, v in as_obj(listing.get("price")).items()
                if k in ("amount", "currency", "type")
            },
            "indexed": listing.get("indexed"),
        },
        "item": {
            k: v
            for k, v in item.items()
            if k.endswith("Mods")
            or k
            in (
                "id",
                "verified",
                "name",
                "typeLine",
                "baseType",
                "ilvl",
                "identified",
                "rarity",
                "corrupted",
                "sanctified",
                "mirrored",
                "split",
                "fractured",
                "doubleCorrupted",
                "sockets",
                "socketedItems",
                "requirements",
                "properties",
                "grantedSkills",
                "quality",
                "talismanTier",
                "frameType",
            )
        },
    }


class Trade2Client:
    """Official PoE2 trade2 client for search + fetch (logged in when a session cookie is set)."""

    def __init__(
        self,
        *,
        cookie: str | None = None,
        proxy: str | None = None,
        timeout: float = 20.0,
        max_wait_sec: float = DEFAULT_MAX_WAIT_SEC,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], float] = time.time,
        offline: bool = False,
        fresh: bool = False,
    ) -> None:
        self.cookie = cookie if cookie is not None else env_cookie()
        headers = {
            "Accept": "application/json",
            "User-Agent": "poe2-helper/1.0 (github.com/Zero6992/poe2_helper)",
        }
        if self.cookie:
            headers["Cookie"] = self.cookie
        self._http = httpx.Client(
            timeout=timeout, headers=headers, transport=transport, proxy=proxy
        )
        self.limiter = TradeGuard(
            max_wait_sec=max_wait_sec, sleep=sleep, now=now, timeout=timeout
        )
        self.offline = offline or os.getenv("POB2_TRADE_OFFLINE") == "1"
        self.fresh = fresh
        self.cache_hits = self.live_requests = 0
        self.oldest_hit = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.limiter.close()
        self._http.close()

    @property
    def logged_in(self) -> bool:
        return bool(self.cookie)

    def usage(self):
        return {
            "offline": self.offline,
            "liveRequests": self.live_requests,
            "cachedEntries": self.cache_hits,
            "oldestCachedAt": (
                datetime.fromtimestamp(self.oldest_hit, timezone.utc).isoformat()
                if self.oldest_hit is not None
                else None
            ),
        }

    def _key(self, route, value):
        # Namespace saved results by session. The budget itself is always shared.
        raw = json.dumps([self.cookie or "", route, value], sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()

    def _reserve(self, route, keys):
        ticket, cached = self.limiter.reserve(
            route, keys, offline=self.offline, fresh=self.fresh
        )
        if cached:
            self.cache_hits += len(cached)
            oldest = min(t for t, _ in cached.values())
            self.oldest_hit = (
                oldest if self.oldest_hit is None else min(self.oldest_hit, oldest)
            )
        return ticket, {k: v for k, (_, v) in cached.items()}

    @contextmanager
    def _request(self, ticket, method, path, *, body=None, params=None):
        response = None
        saved = {}
        try:
            self.live_requests += 1
            response = self._http.request(
                method, f"{TRADE2_BASE_URL}{path}", json=body, params=params
            )
            yield self._decode(response), saved
        except httpx.HTTPError as exc:
            raise TradeError(f"trade2 request failed: {type(exc).__name__}") from exc
        finally:
            # Errors including malformed JSON and every 429 must reach other clients.
            self.limiter.finish(ticket, response, saved)

    def _decode(self, resp):
        if resp.status_code == 429:
            retry = resp.headers.get("retry-after", "").strip()
            hint = f"伺服器要求等候 {retry} 秒。" if retry.isdigit() else ""
            raise RateLimitedError(
                f"Trade2 已限流（429）。{hint}已暫停所有市集請求。"
                "可用 python -m poe2 trade-status 查本機狀態。"
            )
        if resp.status_code in (401, 403):
            raise SessionError(SESSION_HINT)
        try:
            raw: object = resp.json()
        except ValueError as exc:
            raise TradeError(
                f"trade2 returned non-JSON (HTTP {resp.status_code})."
            ) from exc
        payload = as_obj(raw)
        err = as_obj(payload.get("error"))
        if err:
            msg = redact_secrets(str(err.get("message") or "").split("\n", 1)[0])
            if err.get("code") == 2 and "complex" in msg.lower():
                # PoB2 maps this to "Authorization is invalid. Please Re-Log": a sent session that trade2
                # treats as anonymous gets the anonymous complexity limit and a hint to log in.
                if (
                    self.logged_in
                    and "logging in" in str(err.get("message") or "").lower()
                ):
                    raise SessionError(SESSION_HINT)
                raise QueryTooComplexError(msg)
            raise TradeError(f"trade2 error {err.get('code')}: {msg}")
        if not 200 <= resp.status_code < 300 or not isinstance(raw, dict):
            raise TradeError(f"trade2 HTTP {resp.status_code}.")
        return payload

    def search(self, league: str, body: JsonObj) -> JsonObj:
        body = lock_securable_query(body)
        path = f"/api/trade2/search/{TRADE2_REALM}/{quote(league, safe='')}"
        key = self._key("search", [path, body])
        ticket, hits = self._reserve("search", [key])
        if ticket is None:
            return hits[key]
        with self._request(ticket, "POST", path, body=body) as (data, saved):
            ids = data.get("result")
            if (
                isinstance(data.get("id"), str)
                and data["id"]
                and isinstance(ids, list)
                and all(isinstance(i, str) and i.isalnum() for i in ids)
            ):
                saved[key] = {
                    k: data[k] for k in ("id", "total", "result") if k in data
                }
            return data

    def fetch(self, ids: Iterable[str], query_id: str) -> list[JsonObj]:
        # Keep the server's order even when different searches found the same item.
        keys = {str(i): self._key("fetch", str(i)) for i in ids}
        pending = dict(keys)
        rows = {}
        while pending:
            ticket, hits = self._reserve("fetch", pending.values())
            for i, key in list(pending.items()):
                if key in hits:
                    rows[i] = hits[key]
                    del pending[i]
            if ticket is None:
                break
            batch = list(pending)[:MAX_FETCH_IDS]
            path = "/api/trade2/fetch/" + ",".join(batch)
            params = {"query": query_id, "realm": TRADE2_REALM}
            with self._request(ticket, "GET", path, params=params) as (data, saved):
                results = data.get("result")
                if not isinstance(results, list):
                    raise TradeError("Trade2 returned an incomplete fetch result.")
                for entry in results:
                    i = as_obj(entry).get("id")
                    if i in batch:
                        rows[i] = entry
                        saved[pending[i]] = _saved_entry(entry)
                for i in batch:
                    del pending[i]
        return [rows[i] for i in keys if i in rows]


def trade_web_url(league: str, query_id: str) -> str:
    """Browser link for a stored trade2 search."""
    return f"{TRADE2_BASE_URL}/trade2/search/{TRADE2_REALM}/{quote(league, safe='')}/{quote(query_id, safe='')}"
