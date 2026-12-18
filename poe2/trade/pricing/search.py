# SPDX-License-Identifier: GPL-3.0-only
"""Build Trade2 searches and check the returned listings against the target item."""

import math

from ..listings import compact_listing
from ..market import within_budget
from ..query import as_obj, weighted_search_url
from .bases import compatible
from .items import EQUIPMENT, PSEUDOS, listing_item
from .ranking import classify, core_keys, dimensions, fixed, importance, split_damage

TIERS = ("窄區間", "相近數值", "放寬次要詞綴")
CURRENCIES = ("divine", "exalted", "chaos")


def bounds(k, v, tier, *, sceptre=False):
    if fixed(k):
        return {"min": v, "max": v}
    if k.startswith("spirit:") or k == "physicalReduction":
        gap = (0, 1, 2)[tier]
    elif k == "block":
        gap = (1, 2, 4)[tier]
    elif sceptre and k == "spirit":
        gap = (5, 10, 15)[tier]
    elif k in ("move", "repeat"):
        gap = (1, 3, 5)[tier]
    elif k == "crit":
        gap = (0.3, 0.6, 1)[tier]
    elif k in ("dps", "aps"):
        gap = v * (0.06, 0.10, 0.16)[tier]
    else:
        gap = max(1, v * (0.12, 0.22, 0.35)[tier])
    return {"min": max(0, round(v - gap, 2)), "max": round(v + gap, 2)}


def keep_base(item):
    return (
        bool(item.name)
        or "repeat" in item.values
        or item.category == "flask.charm"
        # Trade2's Shield category misses crest shields even with matching AR/ES.
        or item.base.endswith(" Crest Shield")
        or item.base == "Trarthan Cannon"
    )


def search_body(item, tier, currency, *, same_base=False):
    ceiling = tier == len(TIERS)
    spec = {"rarity": {"option": "unique" if item.name else "rare"}}
    flags = {
        "corrupted": item.corrupted,
        "mirrored": item.mirrored,
        "sanctified": item.sanctified,
    }
    filters = {
        "type_filters": {"filters": spec},
        "misc_filters": {
            "filters": {
                k: {"option": str(v).lower()}
                for k, v in flags.items()
                if v or k == "corrupted"
            }
        },
    }
    q = {"filters": filters, "stats": []}
    if same_base or keep_base(item):
        q["type"] = item.base
    else:
        spec["category"] = {"option": item.category}
    if item.name:
        q["name"] = item.name
    if currency != "auto":
        filters["trade_filters"] = {"filters": {"price": {"option": currency}}}
    equipment, stats, alternatives = {}, [], []
    for k in dimensions(item):
        if item.minion_sceptre and importance(item, k) < 1:
            continue
        if tier == 2 and split_damage(item) and k in ("pdps", "edps"):
            continue
        if ceiling and k not in core_keys(item):
            continue
        if (
            not fixed(k)
            and len(stats) + len(equipment) + len(alternatives) >= (6, 4, 3, 6)[tier]
        ):
            break
        # Trade's explicit filter must not include the base's implicit roll.
        # Similarity still verifies the total after fetching each candidate.
        explicit = item.values[k] - item.intrinsic.get(k, 0)
        if explicit <= 0:
            continue
        interval = (
            {"min": explicit if fixed(k) else round(explicit * 0.995, 2)}
            if ceiling
            else bounds(k, explicit, tier, sceptre=item.minion_sceptre)
        )
        if k in EQUIPMENT and (k != "spirit" or item.category == "weapon.sceptre"):
            equipment[k] = interval
        else:
            stat = item.ids.get(k)
            if k in PSEUDOS:
                stat = "pseudo.pseudo_" + PSEUDOS[k]
            elif k == "spirit":
                stat = "explicit.stat_3981240776"
            elif k == "flatES":
                stat = "pseudo.pseudo_total_energy_shield"
            if stat and k in ("level:Attack", "allyDamage"):
                # Trade2 indexes the crafted version separately.
                sources = ["explicit", "crafted"]
                if k == "allyDamage":
                    sources.extend(["desecrated", "fractured"])
                alternatives.append(
                    {
                        "type": "count",
                        "value": {"min": 1},
                        "filters": [
                            {
                                "id": stat.replace("explicit.", prefix + "."),
                                "value": interval,
                            }
                            for prefix in sources
                        ],
                    }
                )
            elif stat:
                stats.append({"id": stat, "value": interval})
    if equipment:
        filters["equipment_filters"] = {"filters": equipment}
    if stats:
        q["stats"] = [{"type": "and", "filters": stats}]
    q["stats"].extend(alternatives)
    return {"query": q, "sort": {"price": "asc"}}


def comparable(target, other):
    if (
        target.name,
        target.category,
        target.corrupted,
        target.mirrored,
        target.sanctified,
    ) != (
        other.name,
        other.category,
        other.corrupted,
        other.mirrored,
        other.sanctified,
    ):
        return False
    if keep_base(target) and target.base != other.base:
        return False
    return compatible(target, other)


def similarity(target, other, tier):
    """Hard guards plus a weighted distance for secondary dimensions, not a build score."""
    if not comparable(target, other):
        return None
    if any(
        fixed(k) and other.values.get(k) != target.values.get(k)
        for k in target.values.keys() | other.values.keys()
    ):
        return None
    keys = dimensions(target)
    damage_keys = {"flatPhysical", "flatFire", "flatCold", "flatLightning", "flatChaos"}
    # Comparable attack jewellery can split its flat damage across different elements.
    combine = tier == 2 and len(damage_keys.intersection(keys)) >= 2
    if combine:
        flat = sum(target.values.get(k, 0) for k in damage_keys)
        other_flat = sum(other.values.get(k, 0) for k in damage_keys)
        if not 0.68 * flat <= other_flat <= 1.35 * flat:
            return None
    total = loss = 0
    for i, k in enumerate(keys):
        x, y = target.values[k], other.values.get(k, 0)
        if combine and k in damage_keys:
            y = x * other_flat / flat
        weight = importance(target, k)
        if tier == 2 and split_damage(target) and k in ("pdps", "edps"):
            # Keep off-profile alternatives for context without treating them
            # as a comparable elemental/physical split.
            loss += weight * min(1, abs(x - y) / x)
            total += weight
            continue
        window = bounds(k, x, tier, sceptre=target.minion_sceptre)
        if target.minion_sceptre and weight < 1:
            loss += weight * min(1, abs(x - y) / x)
            total += weight
            continue
        if (
            k.startswith("spirit:")
            or k in {"dps", "move", "repeat", "crit", "aps", "pdps", "edps"}
            or i < (5, 4, 2)[tier]
            or weight >= 3
        ):
            if not window["min"] <= y <= window["max"] or not y:
                return None
        elif not y and tier == 0:
            return None
        loss += weight * min(1, abs(x - y) / x)
        total += weight
    # A comparable with valuable extra affixes can materially overstate the price.
    extras = sum(
        importance(other, k) >= 2
        for k in other.values.keys() - target.values.keys()
        if k not in EQUIPMENT and not (combine and k in damage_keys)
    )
    score = 1 - loss / max(total, 1) - 0.055 * extras
    return round(score, 4) if score >= 0.66 else None


def panel_window(target, other):
    if not target.attack:
        return 0
    for tier in range(len(TIERS)):
        for k in ("dps", "aps", "crit"):
            if k not in target.values:
                continue
            window = bounds(k, target.values[k], tier)
            if not window["min"] <= other.values.get(k, 0) <= window["max"]:
                break
        else:
            return tier
    return len(TIERS)


def sample(target, entry, tier, currency, scope="standard"):
    row = compact_listing(entry)
    data = as_obj(entry.get("item"))
    if (
        not row.id
        or not data.get("verified", True)
        or data.get("identified") is False
        or (scope == "same" and row.base_type != target.base)
        or (scope == "ordinary" and row.base_type == target.base)
        or row.rarity.lower() != ("unique" if target.name else "rare")
        or row.price_currency not in CURRENCIES
        or not within_budget(
            row, row.price_currency if currency == "auto" else currency, math.inf
        )
    ):
        return None
    other = listing_item(entry)
    if not comparable(target, other):
        return None
    rank = classify(target, other)
    ceiling = tier == len(TIERS)
    if ceiling and rank["relation"] != "better":
        return None
    score = similarity(target, other, min(tier, len(TIERS) - 1))
    if not ceiling and score is None:
        return None
    return {
        **rank,
        "panelTier": panel_window(target, other),
        "id": row.id,
        "name": row.name,
        "base": row.base_type,
        "indexed": row.indexed,
        "tier": tier,
        "similarity": score if score is not None else 0,
        "amount": row.price_amount,
        "currency": row.price_currency,
        "values": other.values,
        "mods": row.mods,
    }


def plans(item, league, currency, rate, scope="standard", chaos_per_div=None):
    previous = {}
    labels = TIERS if item.name else (*TIERS, "更強競品上限")
    for tier, label in enumerate(labels):
        for cur in ("exalted", "divine") if rate and not chaos_per_div else (currency,):
            body = search_body(item, tier, cur, same_base=scope == "same")
            if previous.get(cur) == body:
                continue
            previous[cur] = body
            yield {
                "tier": tier,
                "scope": scope,
                "label": label,
                "currency": cur,
                "body": body,
                "url": weighted_search_url(league, body),
            }
