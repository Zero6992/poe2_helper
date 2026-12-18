# SPDX-License-Identifier: GPL-3.0-only
"""Group comparable listings by seller and currency and estimate an asking price."""

import math
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timezone
from itertools import groupby

from ..client import QueryTooComplexError, TradeError
from ..market import find_listings
from ..query import as_obj
from .bases import reason, saved_base
from .ranking import MIN_SELLERS, dimensions, fresh_market, price_band, ranking
from .sceptres import magic_plans, review_magic
from .search import CURRENCIES, TIERS, plans, sample


def seller_name(entry):
    account = as_obj(as_obj(entry.get("listing")).get("account"))
    return str(account.get("name") or "").strip().casefold()


class Exclusions:
    """Only a known seller or an explicitly supplied ID identifies an own listing."""

    def __init__(self, account, ids):
        self.account = (account or "").strip().casefold()
        if isinstance(ids, str):
            ids = [ids]
        self.ids = {i.strip() for i in ids if i.strip()}
        self.removed = set()

    def own(self, entry):
        listing_id = str(entry.get("id") or "")
        item_id = str(as_obj(entry.get("item")).get("id") or "")
        if (
            (self.account and self.account == seller_name(entry))
            or listing_id in self.ids
            or item_id in self.ids
        ):
            self.removed.add(listing_id or item_id)
            return True
        return False

    def summary(self):
        info = {
            "accountConfigured": bool(self.account),
            "idCount": len(self.ids),
            "excluded": len(self.removed),
        }
        if not self.account and not self.ids:
            info["note"] = "未指定賣家帳號或刊登 ID，保留所有同素質刊登。"
        return info


def sellers(group):
    """Keep the closest match per seller. Do not emit account names."""
    selected = {}
    for seller, row in sorted(
        group,
        key=lambda pair: (pair[1]["tier"], -pair[1]["similarity"], pair[1]["price"]),
    ):
        current = selected.get(seller)
        if current is None or (
            row["relation"] == "better" and row["price"] <= current["price"]
        ):
            selected[seller] = row
    yield from sorted(
        selected.values(), key=lambda m: (m["tier"], -m["similarity"], m["price"])
    )


def include_competitors(matches):
    """Preserve the three closest sellers, then include near-ties at lower prices."""
    if len(matches) <= 12:
        return matches
    nearest = matches[:MIN_SELLERS]
    floor = max(0.8, nearest[0]["similarity"] - 0.08)
    peers, others = [], []
    for m in matches[MIN_SELLERS:]:
        if m["tier"] <= nearest[-1]["tier"] and m["similarity"] >= floor:
            peers.append(m)
        else:
            others.append(m)
    return nearest + sorted(peers, key=lambda m: m["price"]) + others


def cohorts(rows, rate, stale_counts=None):
    """Do not order unlike currencies by their raw amounts or blend their prices."""
    groups = defaultdict(list)
    for seller, m in rows.values():
        unit = "exalted" if rate else m["currency"]
        groups[unit].append((seller, m))
    by_unit = {}
    for unit, group in groups.items():
        retained, stale = fresh_market(list(sellers(group)))
        if stale_counts is not None:
            stale_counts[unit] = stale
        candidates = include_competitors(retained)
        # Prefer the tightest range with support from independent sellers.
        for tier in range(len(TIERS)):
            subset = [m for m in candidates if m["tier"] <= tier]
            band = price_band(subset)
            if band and band["method"] == "peer":
                candidates = subset + [
                    m
                    for m in candidates
                    if m["tier"] > tier and m["relation"] == "better"
                ]
                break
        by_unit[unit] = candidates
    return by_unit


def strongest(groups):
    # Compare evidence, never the face value of different currencies.
    def strength(unit):
        group = groups[unit]
        return (
            bool(price_band(group)),
            -group[min(2, len(group) - 1)]["tier"],
            sum(x["similarity"] for x in group[:3]),
            len(group),
        )

    return max(groups, key=strength, default=None)


def collect(client, item, league, queries, limit, rate, result, exclusions):
    rows = {}
    priced = False
    for tier, group in groupby(queries, key=lambda q: q["tier"]):
        if priced and tier < len(TIERS):
            continue
        for q in group:
            result["searches"].append(q)
            try:
                q["url"], entries = find_listings(client, league, q["body"], limit)
            except QueryTooComplexError:
                result["warnings"].append("市集拒絕較複雜的查詢，嘗試下一區間。")
                q["skipped"] = True
                continue
            except TradeError as exc:
                raise type(exc)(f"{exc}\n{q['url']}") from exc
            q["fetched"] = len(entries)
            for entry in entries:
                if exclusions.own(entry):
                    continue
                m = sample(item, entry, tier, q["currency"], q["scope"])
                if not m or m["id"] in rows:
                    continue
                factor = 1
                if rate and m["currency"] == "divine":
                    factor = rate
                elif rate and m["currency"] == "chaos":
                    if not result["chaosPerDiv"]:
                        continue
                    factor = rate / result["chaosPerDiv"]
                price = round(m["amount"] * factor, 8)
                if not math.isfinite(price) or price <= 0:
                    continue
                m["price"] = price
                rows[m["id"]] = (seller_name(entry) or m["id"], m)
            groups = cohorts(rows, rate)
            q["comparableSellers"] = {k: len(g) for k, g in groups.items()}
        priced = any(
            (price_band(group) or {}).get("method") == "peer"
            for group in cohorts(rows, rate).values()
        )
    if all(q.get("skipped") for q in result["searches"]):
        raise QueryTooComplexError(
            "市集拒絕所有查詢。\n" + result["searches"][-1]["url"]
        )
    return rows


def compare_bases(same, ordinary):
    """Compare supported bands within a currency. Never apply a fixed uplift."""
    groups, review = {}, {}
    for unit in sorted(same.keys() | ordinary.keys()):
        specific = same.get(unit, [])
        general = ordinary.get(unit, [])
        a, b = price_band(specific), price_band(general)
        premium = None
        if a and b:
            # A difference in affix quality alone can look like a base premium.
            close = min(m["similarity"] for m in specific[:3] + general[:3]) >= 0.85
            if (
                close
                and a["range"][0] > b["range"][1]
                and a["recommended"] * 10 >= b["recommended"] * 11
            ):
                use_same = True
                premium = round((a["recommended"] / b["recommended"] - 1) * 100, 1)
                decision = "同底材價帶明顯較高，採同底材行情。"
            elif a["recommended"] < b["recommended"]:
                use_same = True
                decision = "同底材掛價較低，按較低行情估價。"
            else:
                use_same = False
                decision = "未確認底材溢價，採一般行情。"
        elif a:
            use_same = True
            decision = "只有同底材樣本足夠，無法判定溢價。"
        elif b:
            use_same = False
            decision = "同底材樣本不足，僅供參考一般行情。"
        else:
            use_same = len(specific) >= len(general)
            decision = "兩組均不足以估價。"
        groups[unit] = specific if use_same else general
        review[unit] = {
            "sameBase": {"sampleCount": len(specific), "estimate": a},
            "ordinary": {"sampleCount": len(general), "estimate": b},
            "selected": "same" if use_same else "ordinary",
            "premiumPct": premium,
            "decision": decision,
        }
    return groups, review


def examples(matches, band):
    """Keep the selected asks visible even when more than 12 items matched."""
    selected = set(band["sampleIds"]) if band else set()
    ordered = sorted(matches, key=lambda m: m["id"] not in selected)
    return sorted(ordered[:12], key=lambda m: m["price"])


def estimate(
    client,
    item,
    league,
    currency="auto",
    limit=30,
    ex_per_div=None,
    dry_run=False,
    *,
    exclude_account=None,
    exclude_ids=(),
    chaos_per_div=None,
    check_sceptre_bases=False,
):
    if (
        not league.strip()
        or currency not in ("auto", *CURRENCIES)
        or not 1 <= limit <= 50
    ):
        raise ValueError("請檢查聯盟、通貨及每輪樣本數。")
    if ex_per_div is not None and (
        currency != "auto" or not math.isfinite(ex_per_div) or ex_per_div <= 0
    ):
        raise ValueError("--ex-per-div 需要正數及 --currency auto。")
    if chaos_per_div is not None and (
        not ex_per_div or not math.isfinite(chaos_per_div) or chaos_per_div <= 0
    ):
        raise ValueError("--chaos-per-div 需要正數並搭配 --ex-per-div。")
    exclusions = Exclusions(exclude_account, exclude_ids)
    why = reason(item)
    intrinsic_review = bool(why)
    warnings = item.warnings.copy()
    result = {
        "league": league,
        "item": {
            "base": item.base,
            "category": item.category,
            "name": item.name,
            "corrupted": item.corrupted,
            "values": item.values,
            "intrinsic": item.intrinsic,
            "panel": item.panel,
            "mirrored": item.mirrored,
            "sanctified": item.sanctified,
            "keys": dimensions(item),
            "unpricedLines": item.ignored,
        },
        "exPerDiv": ex_per_div,
        "chaosPerDiv": chaos_per_div,
        "selfFilter": exclusions.summary(),
        "warnings": warnings,
        "searches": [],
    }
    market_queries = []
    comparable_units = {}
    minion = item.minion_sceptre and item.values["level:Minion"] in (3, 4)
    saved = saved_base(item, league)
    if check_sceptre_bases:
        if not minion:
            raise ValueError("--check-sceptre-bases 僅支援 +3 或 +4 召喚稀有權杖。")
        result["baseReview"] = {
            "reason": "以同物等門檻、同精魂的 +3 和 +4 召喚藍裝檢查底材。",
            "magic": {"searches": list(magic_plans(item.base, league, currency))},
        }
        if not dry_run and review_magic(
            client, item.base, result, limit, exclusions, seller_name
        ):
            why = "藍裝有價差，另查同底材黃裝與其他底材黃裝。"
    elif saved:
        result["baseGuide"] = saved
        if saved["checkRare"] and not why:
            why = "已記錄的熱門底材，另查同底材成品確認價差。"
    if minion and not why:
        result.setdefault("baseReview", {"reason": "召喚權杖跨底材比價。"})
    scope = "same" if why else "standard"
    queries = list(plans(item, league, currency, ex_per_div, scope, chaos_per_div))
    if why:
        result.setdefault("baseReview", {})["reason"] = why
        values = {k: v - item.intrinsic.get(k, 0) for k, v in item.values.items()}
        values.pop("repeat", None)
        values = {k: v for k, v in values.items() if v > 0}
        reference = replace(item, values=values, intrinsic={})
        if values:
            market_queries = list(
                plans(
                    reference, league, currency, ex_per_div, "ordinary", chaos_per_div
                )
            )
    if dry_run:
        return dict(result, searches=queries + market_queries)
    rows = collect(client, item, league, queries, limit, ex_per_div, result, exclusions)
    stale = {}
    groups = cohorts(rows, ex_per_div, stale)
    result["excludedStale"] = {scope: stale}
    if why:
        market = (
            collect(
                client,
                reference,
                league,
                market_queries,
                limit,
                ex_per_div,
                result,
                exclusions,
            )
            if market_queries
            else {}
        )
        result["excludedStale"]["ordinary"] = {}
        groups, review = compare_bases(
            groups, cohorts(market, ex_per_div, result["excludedStale"]["ordinary"])
        )
        if minion or (saved and saved["checkRare"] and not intrinsic_review):
            # A costly magic base only warrants a second look. Keep all sellers
            # together unless the finished items independently show a premium.
            combined = cohorts({**rows, **market}, ex_per_div)
            for cur, comparison in review.items():
                if comparison["premiumPct"] is None:
                    groups[cur] = combined[cur]
                    comparison.update(
                        selected="all",
                        decision="成品未確認底材溢價，合併同類成品比價。",
                    )
        result["baseReview"]["byCurrency"] = review
        comparable_units = {
            cur: groups[cur]
            for cur, comparison in review.items()
            if comparison["sameBase"]["estimate"] and comparison["ordinary"]["estimate"]
        }
    elif minion:
        result["baseReview"]["byCurrency"] = {}
        for cur, matches in groups.items():
            split = {
                "selected": "all",
                "premiumPct": None,
                "decision": "採跨底材的召喚權杖行情。",
            }
            for key, same in (("sameBase", True), ("ordinary", False)):
                part = [m for m in matches if (m["base"] == item.base) == same]
                split[key] = {"sampleCount": len(part), "estimate": price_band(part)}
            result["baseReview"]["byCurrency"][cur] = split
    result["selfFilter"] = exclusions.summary()
    unit = strongest(comparable_units or groups)
    if why and unit:
        chosen = review[unit]
        if not chosen["sameBase"]["estimate"] or not chosen["ordinary"]["estimate"]:
            warnings.append(chosen["decision"])
    matches = groups.get(unit, [])
    band = price_band(matches)
    if not band:
        warnings.append("獨立賣家不足或低價差距過大，僅列掛價供參考。")
    if any(0 < m["tier"] < len(TIERS) for m in matches[:12]):
        warnings.append("包含放寬條件的近似品，請核對差異。")
    if currency == "auto" and not ex_per_div and len(groups) > 1:
        warnings.append(
            "不同通貨未混算，各自估價，優先列出近似度和樣本支持較好的通貨。"
        )
    if not item.values:
        warnings.append("僅按傳奇名稱與底材搜尋，未能比較數值。")
        band = None
    if band and band["excludedLow"]:
        warnings.append("已排除單筆明顯低於其他賣家的掛價。")
    if band and band["method"] != "peer":
        warnings.append("相近品不足，採用各有優劣的近似品或上下界估價，僅供參考。")
    if band and band["capped"]:
        warnings.append("有主要數值更好且價格較低或相同的競品，已下修建議價。")
    confidence = (
        "不足"
        if not band
        else (
            "中"
            if band["used"] >= 5 and not warnings and matches[0]["similarity"] >= 0.9
            else "低"
        )
    )
    alternatives = {
        cur: {
            "sampleCount": len(group),
            "ranking": ranking(group),
            "estimate": price_band(group) if item.values else None,
            "comparables": examples(group, price_band(group) if item.values else None),
        }
        for cur, group in groups.items()
        if cur != unit
    }
    if ex_per_div and band:
        band["divineEquivalent"] = {
            k: round(band[k] / ex_per_div, 4) for k in ("quick", "recommended")
        }
        if chaos_per_div:
            band["chaosEquivalent"] = {
                k: round(band[k] * chaos_per_div / ex_per_div, 2)
                for k in ("quick", "recommended")
            }
    result.update(
        otherCurrencies=alternatives,
        asOf=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        currency=unit,
        estimate=band,
        confidence=confidence,
        sampleCount=len(matches),
        ranking=ranking(matches),
        comparables=examples(matches, band),
        note="市集直購掛價，不能保證成交價格或時間。",
    )
    return result
