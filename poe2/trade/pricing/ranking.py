# SPDX-License-Identifier: GPL-3.0-only
"""Compare the important rolls in each direction, independently of listing price."""

import math
from datetime import datetime, timezone
from statistics import median

from .items import DEFENCES, REFERENCE

MIN_SELLERS = 3


def fixed(k):
    return k.startswith("level:") or k == "extraArrows"


def split_damage(item):
    dps = item.values.get("dps", 0)
    return (
        dps > 0
        and min(item.values.get("pdps", 0), item.values.get("edps", 0)) >= 0.3 * dps
    )


def importance(item, k):
    v = item.values[k]
    if fixed(k) or k.startswith("spirit:"):
        return 10
    shield = item.category in ("armour.shield", "armour.buckler")
    if k == "physicalReduction" or (shield and k == "block"):
        return 3
    if item.minion_sceptre:
        if k == "allyDamage":
            return 5
        if k in (
            "allyCritChance",
            "allyCritBonus",
            "allyAttackSpeed",
            "allyCastSpeed",
            "minionLife",
        ):
            return 2.5
        if k == "allyEleRes":
            return 1.8
        if k in ("mana", "manaRegen", "str", "dex", "int", "allyLifeRegen"):
            return 0.5
    if k == "dps":
        return 9
    if k in ("pdps", "edps"):
        if split_damage(item):
            return 2.5
        return 4 if v >= 0.7 * item.values.get("dps", 0) else 0
    if k == "crit":
        return 4 if v > 5.5 else 1
    if k == "aps":
        return 1
    if k in (
        "move",
        "repeat",
        "spirit",
        "maxEleRes",
        "bowProjectileChance",
        "quiverBonus",
    ):
        return 5
    if k in (
        "critBonus",
        "critDamage",
        "attackCritDamage",
        "attackSpeed",
        "castSpeed",
        "spellDamage",
    ):
        return 3
    weight = min(3, 2 * v / REFERENCE.get(k, 18 if k.startswith("flat") else 30))
    if k == "chaosRes" or (k == "eleRes" and shield):
        weight = max(weight, 1.5)
    if k in DEFENCES and v == max(item.values.get(n, 0) for n in DEFENCES):
        weight = max(weight, 2.2)
    return weight


def dimensions(item):
    return sorted(
        (k for k in item.values if importance(item, k) > 0),
        key=lambda k: (-importance(item, k), k),
    )


def core_keys(item):
    """Relevant metrics for dominance. Avoid double-counting minor DPS components."""
    keys = set()
    for k, v in item.values.items():
        if k in ("pdps", "edps"):
            if v >= 0.55 * item.values.get("dps", 0) or split_damage(item):
                keys.add(k)
        elif k in {
            "crit",
            "aps",
            "dps",
            "move",
            "repeat",
            "spirit",
            "maxEleRes",
        } or fixed(k):
            keys.add(k)
        elif item.attack and k in ("str", "dex", "int", "accuracy"):
            # Utility rolls remain in similarity, not a substitute for damage.
            continue
        elif importance(item, k) >= 1.5 or (not item.attack and k in DEFENCES):
            keys.add(k)
    return keys or set(dimensions(item)[:3])


def classify(target, other):
    """A trade-off cannot establish a hard ceiling. Ignore tooltip rounding."""
    if target.name:
        # Uniques may have rolls for which lower is better.
        return {"relation": "peer", "higher": [], "lower": []}
    keys = core_keys(target)
    # A different elemental/physical split is not automatically an upgrade.
    for k in core_keys(other) - keys:
        if k not in ("pdps", "edps") and importance(other, k) >= 2:
            keys.add(k)
    higher, lower = [], []
    stronger = weaker = False
    for k in sorted(keys):
        x, y = target.values.get(k, 0), other.values.get(k, 0)
        gap = abs(x - y)
        if gap <= (0 if fixed(k) else max(0.005, x * 0.005)):
            continue
        tolerance = {
            "crit": 0.25,
            "aps": x * 0.03,
            "dps": x * 0.03,
            "move": 1,
            "repeat": 1,
            "pdps": x * 0.08,
            "edps": x * 0.08,
        }.get(k, 0 if fixed(k) else x * 0.10)
        if y > x:
            higher.append(k)
            stronger |= gap > tolerance
        else:
            lower.append(k)
            weaker |= gap > tolerance
    if not stronger and not weaker:
        relation = "peer"
    elif not lower:
        relation = "better"
    elif not higher:
        relation = "worse"
    else:
        relation = "mixed"
    return {"relation": relation, "higher": higher, "lower": lower}


def fresh_market(matches, now=None):
    """Only discard stale asks also demonstrably above the recent market."""
    now = now or datetime.now(timezone.utc)
    old = []
    fresh = []
    for m in matches:
        try:
            stamp = datetime.fromisoformat(m.get("indexed", "").replace("Z", "+00:00"))
            (old if (now - stamp).days >= 3 else fresh).append(m)
        except (ValueError, TypeError):
            continue
    if len(fresh) < MIN_SELLERS or not old:
        return matches, 0
    threshold = median(sorted(m["price"] for m in fresh)[:5]) * 1.5
    discard = {m["id"] for m in old if m["price"] > threshold}
    return [m for m in matches if m["id"] not in discard], len(discard)


def competitive_prices(group):
    prices = sorted(m["price"] for m in group)
    if (
        len(prices) >= 3
        and prices[0] * 1.8 < prices[1]
        and prices[2] <= prices[1] * 1.35
    ):
        return prices[1:], prices[:1]
    return prices, []


def ranking(matches):
    summary = {}
    for relation in ("better", "peer", "worse", "mixed"):
        group = [m for m in matches if m.get("relation", "peer") == relation]
        prices, discarded = competitive_prices(group)
        summary[relation] = {
            "count": len(group),
            "lowest": prices[0] if prices else None,
            "prices": prices[:5],
            "excludedLow": discarded,
        }
        if prices:
            first = next(m for m in group if m["price"] == prices[0])
            summary[relation]["example"] = {
                k: first[k]
                for k in (
                    "id",
                    "base",
                    "amount",
                    "currency",
                    "values",
                    "higher",
                    "lower",
                )
                if k in first
            }
    summary["ceiling"] = summary["better"]["lowest"]
    summary["weakerReference"] = summary["worse"]["lowest"]
    return summary


def price_band(matches):
    """Price peers first. Stronger offers constrain the ask, weaker ones only inform it."""
    if len(matches) < MIN_SELLERS:
        return None
    info = ranking(matches)
    ceiling = info["ceiling"]
    weak = info["weakerReference"]
    peers = [m for m in matches if m.get("relation", "peer") == "peer"]
    method = "peer"
    selected = peers[:12]
    prices, discarded = competitive_prices(selected)
    if len(prices) < MIN_SELLERS:
        # Use close trade-offs for sparse markets, never use them as a ceiling.
        approximate = [
            m
            for m in matches
            if m.get("relation") == "mixed" and m["similarity"] >= 0.8
        ]
        if approximate:
            method = "mixed"
            # Match the closest panel window with enough independent asks,
            # even when other affixes forced a wider Trade2 search.
            for tier in sorted({m.get("panelTier", 0) for m in approximate}):
                near = [m for m in approximate if m.get("panelTier", 0) <= tier]
                selected = (peers + near)[:12]
                prices, discarded = competitive_prices(selected)
                if len(prices) >= MIN_SELLERS:
                    break
    selected = [m for m in selected if m["price"] not in discarded]
    sides = [
        m
        for m in matches
        if m.get("relation") in ("better", "worse")
        and m["price"] not in info[m["relation"]]["excludedLow"]
    ]
    if len(prices) >= MIN_SELLERS and prices[2] <= prices[0] * 2:
        low = prices[0]
        typical = median(prices[:5])
    elif (
        ceiling
        and weak
        and weak < ceiling <= weak * 2.5
        and len(sides) + len(prices) >= MIN_SELLERS
        and (not prices or prices[0] >= weak)
    ):
        # Without a stable peer band, interpolate only inside a supported interval.
        method = "bracket"
        low = weak
        typical = min((weak + ceiling) / 2, min(prices, default=ceiling))
        selected += sides
    else:
        return None
    step = (
        1 if float(low).is_integer() else 10 ** min(-1, math.floor(math.log10(low)) - 2)
    )

    def tick(x):
        return float(f"{max(step, math.floor(x / step + 1e-9) * step):.10g}")

    ask = tick(
        typical if method == "bracket" else min(typical, max(low + step, low * 1.12))
    )
    # With only one or two true peers, pricier trade-offs are weak evidence
    # for outpricing an equally good listing.
    if method == "mixed" and peers:
        ask = min(ask, max(low, info["peer"]["lowest"]))
    fast = tick(low - step) if low >= 20 or low < 1 else tick(low)
    if low >= 1:
        fast = max(1, fast)
    if low >= 20 and not float(low).is_integer():
        fast = tick(low * 0.95)
    uncapped = ask
    if ceiling and ask >= ceiling:
        # Never round a sub-unit competing price back up to one currency unit.
        step = min(step, 10 ** math.floor(math.log10(ceiling / 10)))
        ask = tick(min(ceiling - step, ceiling * 0.95))
        fast = min(fast, ask)
    return {
        "quick": fast,
        "recommended": ask,
        "range": [low, typical],
        "excludedLow": discarded,
        "used": len(selected),
        "sampleIds": [m["id"] for m in selected if "id" in m],
        "method": method,
        "beforeCeiling": uncapped,
        "capped": ask < uncapped,
    }
