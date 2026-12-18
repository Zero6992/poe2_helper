# SPDX-License-Identifier: GPL-3.0-only
"""The checked-in guide selects scopes, not prices or sellers."""

import unittest
from unittest.mock import Mock

from poe2.__main__ import parse_args
from poe2.trade.pricing import estimate
from poe2.trade.pricing.bases import base_guide
from poe2.trade.pricing.input import catalogue, key
from poe2.trade.pricing.items import parse_item
from poe2.trade.pricing.search import search_body, similarity

LEAGUE = "Conquerors of Wraeclast"
BLUE_TARGET = """Rarity: Rare
Synthetic Demand
Rattling Sceptre
Spirit: 130
+3 to Level of all Minion Skills
Allies in your Presence deal 80% increased Damage"""
SHOES = """稀有度：稀有
測試
速行輕鞋
增加35%移動速度
+100最大生命"""


class SavedBases(unittest.TestCase):
    def test_buckler_and_crest_trade_queries(self):
        text = "Rarity: Rare\nSynthetic\nDesert Buckler\nChance to Block: 20%"
        buckler = search_body(parse_item(text), 0, "auto")["query"]
        spec = buckler["filters"]["type_filters"]["filters"]
        self.assertEqual(spec["category"]["option"], "armour.buckler")
        crest = parse_item(text.replace("Desert Buckler", "Vaal Crest Shield"))
        self.assertEqual(search_body(crest, 0, "auto")["query"]["type"], crest.base)

    def test_shield_base_review_is_scoped_to_tower_shields(self):
        text = "Rarity: Rare\nSynthetic\nTawhoan Tower Shield\nArmour: 1200"
        tower = parse_item(text)
        report = estimate(None, tower, LEAGUE, dry_run=True)
        self.assertEqual({q["scope"] for q in report["searches"]}, {"same", "ordinary"})
        self.assertIsNone(
            similarity(
                tower,
                parse_item(
                    text.replace("Tawhoan Tower Shield", "Blacksteel Crest Shield")
                ),
                2,
            )
        )

    def test_shield_uses_panel_and_additional_reduction(self):
        text = """稀有度：稀有
合成塔盾
要塞塔盾
品質：+20%
格檔機率：26%
護甲值：1280
增加18%護甲值、閃避和能量護盾
+251護甲值
增加107%護甲值
額外6%物理傷害減免
+23%閃電抗性
+19%冰冷抗性"""
        item = parse_item(text)
        self.assertEqual(
            item.values,
            {
                "ar": 1280,
                "block": 26,
                "eleRes": 42,
                "physicalReduction": 6,
            },
        )
        other = parse_item(
            text.replace("格檔", "格擋").replace(
                "額外6%物理傷害減免", "6% additional Physical Damage Reduction"
            )
        )
        self.assertEqual(other.values, item.values)
        query = search_body(item, 0, "auto")["query"]
        filters = query["filters"]["equipment_filters"]["filters"]
        self.assertEqual(filters["block"], {"min": 25, "max": 27})
        stats = {f["id"]: f["value"] for g in query["stats"] for f in g["filters"]}
        self.assertEqual(stats["explicit.stat_3771516363"], {"min": 6, "max": 6})
        self.assertIn("pseudo.pseudo_total_elemental_resistance", stats)
        other.values.pop("physicalReduction")
        self.assertIsNone(similarity(item, other, 2))

    def test_grenade_only_cannon_is_separate(self):
        text = "Rarity: Rare\nTest\nTrarthan Cannon\nDPS: 501"
        cannon = parse_item(text)
        other = parse_item(text.replace("Trarthan Cannon", "錯綜十字弓"))
        self.assertIsNone(similarity(cannon, other, 2))
        self.assertIsNone(similarity(other, cannon, 2))
        plans = estimate(None, cannon, LEAGUE, dry_run=True)["searches"]
        for plan in plans:
            self.assertEqual(plan["body"]["query"]["type"], cannon.base)

    def test_spell_weapons_require_the_same_skill_and_level(self):
        text = "稀有度：稀有\n測試\n調和法杖\n+3全部法術技能等級"
        target = parse_item(text)
        other = text.replace("調和", "虹吸")
        self.assertEqual(target.values, {"level:Spell": 3})
        self.assertEqual(similarity(target, parse_item(other), 0), 1)
        for line in (other.replace("+3", "+2"), other.replace("法術", "冰冷法術")):
            self.assertIsNone(similarity(target, parse_item(line), 2))
        report = estimate(None, target, LEAGUE, dry_run=True)
        self.assertEqual({q["scope"] for q in report["searches"]}, {"same", "ordinary"})
        self.assertNotIn("magic", report["baseReview"])

    def test_minion_helmet_guide_is_specific_to_minions(self):
        text = "稀有度：稀有\n測試\n先祖頭冠\n+120最大生命"
        report = estimate(None, parse_item(text), LEAGUE, dry_run=True)
        self.assertNotIn("baseGuide", report)
        report = estimate(
            None, parse_item(text + "\n+2全部召喚物技能等級"), LEAGUE, dry_run=True
        )
        self.assertTrue(report["baseGuide"]["checkRare"])

    def test_catalogue(self):
        bases, _, categories = catalogue()
        for category, group in base_guide()["categories"].items():
            for name, data in group["bases"].items():
                with self.subTest(base=name):
                    self.assertEqual(categories[name], category)
                    self.assertEqual(bases[key(data["nameZh"])], name)
                    self.assertNotIn("price", data)
                    self.assertNotIn("seller", data)
                    if data["checkRare"] and "sampleCount" in data:
                        self.assertGreaterEqual(data["sampleCount"], 3)

    def test_default_does_not_request_magic_or_cache_prices(self):
        for text, expected in [
            (BLUE_TARGET, True),
            (BLUE_TARGET.replace("Rattling", "Wrath"), False),
            (SHOES, True),
        ]:
            with self.subTest(text=text):
                client = Mock()
                client.search.return_value = {"id": "test", "result": []}
                client.fetch.return_value = []
                result = estimate(client, parse_item(text), LEAGUE)
                self.assertEqual(result["baseGuide"]["checkRare"], expected)
                self.assertIsNone(result["estimate"])
                self.assertNotIn("magic", result["baseReview"])
                self.assertEqual(
                    "same" in [q["scope"] for q in result["searches"]], expected
                )
                for call in client.search.call_args_list:
                    spec = call.args[1]["query"]["filters"]["type_filters"]["filters"]
                    self.assertEqual(spec["rarity"]["option"], "rare")

    def test_scope_and_manual_check(self):
        for text, league in [
            (BLUE_TARGET, "Other League"),
            (SHOES, "Other League"),
            (BLUE_TARGET.replace("+3", "+1"), LEAGUE),
        ]:
            result = estimate(None, parse_item(text), league, dry_run=True)
            self.assertNotIn("baseGuide", result)
            self.assertNotIn("magic", result.get("baseReview", {}))
        args = ["price", "test.txt", "--league", LEAGUE]
        self.assertFalse(parse_args(args).check_sceptre_bases)
        self.assertTrue(
            parse_args(args + ["--check-sceptre-bases"]).check_sceptre_bases
        )
        result = estimate(
            None,
            parse_item(BLUE_TARGET),
            LEAGUE,
            dry_run=True,
            check_sceptre_bases=True,
        )
        self.assertEqual(len(result["baseReview"]["magic"]["searches"]), 4)

    def test_no_base_markup_when_current_rare_prices_match(self):
        rows = []
        for i, base in enumerate(["Quickslip Shoes"] * 3 + ["Charmed Shoes"] * 3):
            rows.append(
                {
                    "id": str(i),
                    "listing": {
                        "account": {"name": f"seller{i}#9999"},
                        "price": {"amount": 9, "currency": "divine"},
                    },
                    "item": {
                        "baseType": base,
                        "typeLine": base,
                        "rarity": "Rare",
                        "explicitMods": [
                            "35% increased Movement Speed",
                            "+100 to maximum Life",
                        ],
                    },
                }
            )
        client = Mock()
        client.search.return_value = {"id": "q", "result": [r["id"] for r in rows]}
        client.fetch.return_value = rows
        result = estimate(client, parse_item(SHOES), LEAGUE)
        review = result["baseReview"]["byCurrency"]["divine"]
        self.assertIsNone(review["premiumPct"])
        self.assertEqual(review["selected"], "all")
        self.assertEqual(result["sampleCount"], 6)
        self.assertEqual(result["estimate"]["recommended"], 9)
