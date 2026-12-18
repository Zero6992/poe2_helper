# SPDX-License-Identifier: GPL-3.0-only
"""Look for demand for a minion sceptre base before checking the finished item."""

from collections import defaultdict
from statistics import median

from ..listings import compact_listing
from ..market import find_listings, within_budget
from ..query import as_obj, weighted_search_url
from .items import listing_item
from .ranking import MIN_SELLERS


def magic_plans(base, league, currency):
    # +4 requires ilvl 78. Hold both ilvl floor and Spirit constant for +3.
    for level in (3, 4):
        for same in (False, True):
            kinds = {"rarity": {"option": "magic"}}
            filters = {
                "type_filters": {"filters": kinds},
                "misc_filters": {
                    "filters": {"ilvl": {"min": 78}, "corrupted": {"option": "false"}}
                },
                "equipment_filters": {"filters": {"spirit": {"min": 100, "max": 100}}},
            }
            skill = {
                "id": "explicit.stat_2162097452",
                "value": {"min": level, "max": level},
            }
            query = {"filters": filters, "stats": [{"type": "and", "filters": [skill]}]}
            if same:
                query["type"] = base
            else:
                kinds["category"] = {"option": "weapon.sceptre"}
            if currency != "auto":
                filters["trade_filters"] = {"filters": {"price": {"option": currency}}}
            body = {"query": query, "sort": {"price": "asc"}}
            yield {
                "level": level,
                "scope": "same" if same else "ordinary",
                "body": body,
                "url": weighted_search_url(league, body),
            }


def summary(offers):
    # Each seller gets one vote in each separate comparison.
    prices = sorted(offers.values())
    return {
        "sampleCount": len(prices),
        "lowestFive": prices[:5],
        "lowMedian": median(prices[:5]) if len(prices) >= MIN_SELLERS else None,
    }


def review_magic(client, base, report, limit, exclusions, seller_name):
    """Blue prices are evidence for a separate rare search, never a multiplier."""
    samples = defaultdict(lambda: defaultdict(dict))
    rate, chaos = report["exPerDiv"], report["chaosPerDiv"]
    currency_rates = {
        "exalted": 1,
        "divine": rate,
        "chaos": rate / chaos if chaos else None,
    }
    checks = report["baseReview"]["magic"]
    for plan in checks["searches"]:
        level, side = plan["level"], plan["scope"]
        plan["url"], entries = find_listings(
            client, report["league"], plan["body"], limit
        )
        plan["fetched"] = len(entries)
        for entry in entries:
            if exclusions.own(entry):
                continue
            row = compact_listing(entry)
            seller = seller_name(entry)
            data = as_obj(entry.get("item"))
            if (
                not seller
                or not row.id
                or not data.get("verified", True)
                or data.get("identified") is False
                or row.rarity.lower() != "magic"
                or (row.base_type == base) != (side == "same")
                or (row.ilvl or 0) < 78
                or row.corrupted
                or data.get("mirrored")
                or data.get("sanctified")
                or row.price_currency not in currency_rates
                or not within_budget(row, row.price_currency, float("inf"))
            ):
                continue
            candidate = listing_item(entry)
            if (
                not candidate.minion_sceptre
                or candidate.values.get("spirit") != 100
                or candidate.values["level:Minion"] != level
            ):
                continue
            factor = currency_rates[row.price_currency]
            unit = "exalted" if rate and factor else row.price_currency
            price = round(row.price_amount * (factor or 1), 8)
            groups = samples[level, unit]
            for key in [side] + ([side + "Single"] if len(row.mods) == 1 else []):
                groups[key][seller] = min(price, groups[key].get(seller, price))

    checks["byLevel"] = {}
    for (level, unit), groups in samples.items():
        stats = {
            k: summary(groups[k])
            for k in ("same", "ordinary", "sameSingle", "ordinarySingle")
        }
        # Screen out expensive secondary modifiers by checking the one-line bases as well.
        pairs = [(stats["same" + s], stats["ordinary" + s]) for s in ("", "Single")]
        stats["checkRare"] = all(
            a["lowMedian"] and b["lowMedian"] and a["lowMedian"] >= 1.1 * b["lowMedian"]
            for a, b in pairs
        )
        checks["byLevel"].setdefault(str(level), {})[unit] = stats
    return any(
        s["checkRare"] for units in checks["byLevel"].values() for s in units.values()
    )
