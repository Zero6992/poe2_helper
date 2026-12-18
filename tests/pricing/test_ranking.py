# SPDX-License-Identifier: GPL-3.0-only
"""Synthetic price comparisons and Trade2 search responses only."""

from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import Mock

from poe2.trade.pricing import estimate
from poe2.trade.pricing.items import parse_item
from poe2.trade.pricing.ranking import classify, fresh_market, price_band, ranking
from poe2.trade.pricing.search import search_body

EXAMPLE = """稀有度：稀有
測試
風暴匕首
品質：+20%
物理傷害：50到150
元素傷害：100到200
每秒攻擊次數：2.00
暴擊率：15.00%
+2 全部攻擊技能等級"""


def weapon(
    n, amount, dps=500, physical=200, crit=15, level=2, currency="divine", seller=None
):
    return {
        "id": str(n),
        "listing": {
            "account": {"name": seller or f"test{n}#1111"},
            "price": {"currency": currency, "amount": amount},
        },
        "item": {
            "baseType": "Storm Dagger",
            "typeLine": "Storm Dagger",
            "name": "Test",
            "rarity": "Rare",
            "craftedMods": [f"+{level} to Level of all Attack Skills"],
            "extended": {
                "dps": dps,
                "pdps": physical,
                "edps": dps - physical,
                "crit": crit,
                "aps": 2,
            },
        },
    }


def fake_client(peers, upgrades):
    rows = {x["id"]: x for x in peers + upgrades}

    def search(league, body):
        q = body["query"]
        ceiling = "max" not in q["filters"]["equipment_filters"]["filters"]["dps"]
        return {
            "id": "test",
            "result": [r["id"] for r in (upgrades if ceiling else peers)],
        }

    c = Mock()
    c.search.side_effect = search
    c.fetch.side_effect = lambda ids, query_id: [rows[i] for i in ids]
    return c


class ComparisonTests(TestCase):
    def test_bow_overlay_panel_and_trade_mods(self):
        text = """PoE Overlay II - Evaluate
狂戰者之弓
物品稀有度：RARE
每秒造成傷害：381.5
物理傷害：141.5
元素傷害：240
暴率：7.2%
每秒攻擊次數：1.4
弓攻擊擁有33%滿溢機率發射一個額外投射物
增加38%從已裝備箭袋獲得的加成"""
        item = parse_item(text)
        self.assertEqual(
            item.values,
            {
                "dps": 381.5,
                "pdps": 141.5,
                "edps": 240,
                "crit": 7.2,
                "aps": 1.4,
                "bowProjectileChance": 33,
                "quiverBonus": 38,
            },
        )
        query = search_body(item, 0, "auto")["query"]
        ids = {f["id"] for g in query["stats"] for f in g["filters"]}
        self.assertEqual(ids, {"explicit.stat_2463230181", "explicit.stat_1200678966"})

    def test_gemini_does_not_search_for_an_extra_explicit_roll(self):
        text = (
            "Rarity: Rare\nTest\nGemini Bow\nDPS: 370\n"
            "Bow Attacks have +50% Surpassing chance to fire an additional Projectile (implicit)"
        )
        item = parse_item(text)
        self.assertEqual(item.intrinsic, {"bowProjectileChance": 50})
        self.assertEqual(
            search_body(item, 0, "auto", same_base=True)["query"]["stats"], []
        )
        item.add_mod(
            "Bow Attacks have +30% Surpassing chance to fire an additional Projectile"
        )
        self.assertEqual(item.values["bowProjectileChance"], 80)
        query = search_body(item, 0, "auto", same_base=True)["query"]
        self.assertEqual(query["stats"][0]["filters"][0]["value"]["min"], 26.4)

    def test_query_seeks_cheaper_upgrades_after_tight_band(self):
        item = parse_item(EXAMPLE)
        self.assertEqual(item.values["dps"], 500)
        peers = [weapon(i, 5) for i in range(3)]
        client = fake_client(
            peers,
            [
                weapon(4, 2, dps=650, physical=260, level=3),
                weapon(5, 1, dps=700, physical=270, seller="Self#1111"),
                weapon(6, 1, dps=700, physical=270, level=1),
            ],
        )
        out = estimate(client, item, "Test", exclude_account="Self#1111")
        self.assertEqual(client.search.call_count, 2)
        first, last = out["searches"]
        for q in (first, last):
            g = q["body"]["query"]["stats"][0]
            self.assertEqual(g["type"], "count")
            self.assertEqual(g["value"]["min"], 1)
            self.assertEqual(
                {s["id"] for s in g["filters"]},
                {"explicit.stat_3035140377", "crafted.stat_3035140377"},
            )
        self.assertNotIn(
            "max", last["body"]["query"]["stats"][0]["filters"][0]["value"]
        )
        self.assertEqual(out["selfFilter"]["excluded"], 1)
        self.assertEqual(out["ranking"]["better"]["count"], 1)
        self.assertEqual(out["ranking"]["peer"]["count"], 3)
        self.assertEqual(out["ranking"]["ceiling"], 2)
        self.assertEqual(out["estimate"]["beforeCeiling"], 5)
        self.assertTrue(out["estimate"]["capped"])
        self.assertLess(out["estimate"]["recommended"], 2)
        self.assertLessEqual(out["estimate"]["quick"], out["estimate"]["recommended"])

    def test_no_ceiling_for_lower_elemental_damage_or_lower_crit(self):
        target = parse_item(EXAMPLE)
        for other in [
            EXAMPLE.replace("50到150", "200到350").replace("100到200", "10到20"),
            EXAMPLE.replace("15.00", "13.00").replace("100到200", "130到250"),
        ]:
            self.assertEqual(classify(target, parse_item(other))["relation"], "mixed")
        peers = [weapon(i, 5) for i in range(3)]
        r = estimate(
            fake_client(
                peers, [weapon(5, 1, 610, 480), weapon(6, 1, 600, 260, crit=12)]
            ),
            target,
            "Test",
        )
        self.assertIsNone(r["ranking"]["ceiling"])
        self.assertEqual(r["estimate"]["recommended"], 5)

    def test_armour_and_jewellery_direction(self):
        for base, stat in [
            ("Gold Ring", "+30% to Fire Resistance"),
            ("Felt Cap", "Evasion Rating: 190"),
        ]:
            text = f"Rarity: Rare\nTest\n{base}\n+100 to maximum Life\n{stat}"
            a = parse_item(text)
            b = parse_item(text.replace("100", "135"))
            self.assertEqual(classify(a, b)["relation"], "better")
            self.assertEqual(classify(b, a)["relation"], "worse")
            self.assertEqual(classify(a, a)["relation"], "peer")

    def test_weak_asks_do_not_inflate_or_set_a_price(self):
        weak = [{"price": p, "relation": "worse"} for p in (10, 11, 12)]
        self.assertIsNone(price_band(weak))
        result = price_band(weak + [{"price": 4, "relation": "peer"}] * 3)
        self.assertEqual(result["recommended"], 4)
        self.assertEqual(result["used"], 3)
        bracket = [{"price": p, "relation": "better"} for p in (4, 5)] + [
            {"price": 2, "relation": "worse"}
        ]
        self.assertEqual(price_band(bracket)["recommended"], 3)
        self.assertIsNone(price_band(bracket[:2]))

    def test_tradeoffs_use_nearest_panel_and_respect_peer(self):
        peer = {"price": 35, "relation": "peer"}
        near = [
            {"price": p, "relation": "mixed", "similarity": 0.91, "panelTier": 0}
            for p in (45, 50, 55)
        ]
        broad = [
            {"price": p, "relation": "mixed", "similarity": 0.88, "panelTier": 2}
            for p in (12, 13, 14)
        ]
        band = price_band([peer] + broad + near)
        self.assertEqual(band["method"], "mixed")
        self.assertEqual(band["used"], 4)
        self.assertEqual(band["recommended"], 35)

    def test_stale_above_market_and_spurious_ceiling(self):
        rows = [
            {"id": str(i), "price": price, "indexed": day}
            for i, (price, day) in enumerate(
                [
                    (33, "2026-01-01T02:00:00Z"),
                    (4, "2026-01-01T03:00:00Z"),
                    (5, "2026-01-08T00:00:00Z"),
                    (6, "2026-01-08T05:00:00Z"),
                    (5, "2026-01-08T06:00:00Z"),
                    (11, "unknown"),
                ]
            )
        ]
        current = datetime(2026, 1, 8, 8, tzinfo=timezone.utc)
        kept, discarded = fresh_market(rows, current)
        self.assertEqual(discarded, 1)
        self.assertEqual(kept, rows[1:])
        self.assertEqual(fresh_market(rows[:4], current)[1], 0)
        info = ranking([{"price": p, "relation": "better"} for p in (1, 5, 5, 6)])
        self.assertEqual(info["ceiling"], 5)
        self.assertEqual(info["better"]["excludedLow"], [1])

    def test_chaos_and_divine_compete_after_conversion(self):
        peers = [weapon(i, 3) for i in range(3)]
        competitor = weapon(4, 30, 590, 230, currency="chaos")
        item = parse_item(EXAMPLE)
        r = estimate(
            fake_client(peers, [competitor]),
            item,
            "Test",
            ex_per_div=100,
            chaos_per_div=20,
        )
        self.assertEqual(r["ranking"]["ceiling"], 150)
        self.assertLess(r["estimate"]["chaosEquivalent"]["recommended"], 30)
        self.assertLess(r["estimate"]["divineEquivalent"]["recommended"], 1.5)
        for invalid in (0, float("nan"), -1):
            with self.assertRaises(ValueError):
                estimate(
                    None,
                    item,
                    "Test",
                    dry_run=True,
                    ex_per_div=100,
                    chaos_per_div=invalid,
                )
        with self.assertRaises(ValueError):
            estimate(None, item, "Test", dry_run=True, chaos_per_div=20)
