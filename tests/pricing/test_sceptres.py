# SPDX-License-Identifier: GPL-3.0-only
"""Synthetic market snapshots for minion sceptres."""

from unittest import TestCase
from unittest.mock import Mock

from poe2.trade.pricing import estimate
from poe2.trade.pricing.items import parse_item
from poe2.trade.pricing.search import search_body, similarity

TEXT = """稀有度: 稀有
測試
暴怒權杖
精魂: 140
+3全部召喚物技能等級
增加40%精魂
處於你存在範圍中的友方增加28%暴擊率
處於你存在範圍中的友方增加29%暴擊傷害加成
增加80%處於你存在範圍中的友方所造成的傷害"""


def row(i, base, price, magic=False, level=3):
    item = {
        "baseType": base,
        "typeLine": base,
        "ilvl": 80,
        "rarity": "Magic" if magic else "Rare",
        "explicitMods": [f"+{level} to Level of all Minion Skills"],
        "extended": {"spirit": 100 if magic else 140},
    }
    if not magic:
        item["explicitMods"] += [
            "Allies in your Presence have 28% increased Critical Hit Chance",
            "Allies in your Presence have 29% increased Critical Damage Bonus",
        ]
        item["desecratedMods"] = ["Allies in your Presence deal 80% increased Damage"]
    return {
        "id": str(i),
        "listing": {
            "account": {"name": f"test{i}#7777"},
            "price": {"amount": price, "currency": "divine"},
        },
        "item": item,
    }


def market(entries):
    client = Mock()
    client.search.return_value = {
        "id": "synthetic",
        "result": [e["id"] for e in entries],
    }
    client.fetch.return_value = entries
    return client


class MinionMarket(TestCase):
    def test_stats_and_cross_base(self):
        target = parse_item(TEXT)
        self.assertEqual(target.ignored, [])
        self.assertEqual(
            target.values,
            {
                "spirit": 140,
                "level:Minion": 3,
                "allyDamage": 80,
                "allyCritChance": 28,
                "allyCritBonus": 29,
            },
        )
        for name in ("徵兆權杖", "雜響權杖", "時序權杖"):
            self.assertEqual(
                similarity(target, parse_item(TEXT.replace("暴怒權杖", name)), 0), 1
            )
        other = parse_item(TEXT.replace("140", "100"))
        self.assertIsNone(similarity(target, other, 2))
        self.assertIsNone(similarity(target, parse_item(TEXT.replace("+3", "+4")), 2))
        query = search_body(target, 0, "auto")["query"]
        self.assertNotIn("type", query)
        self.assertIn("desecrated.stat_1798257884", str(query))
        self.assertNotIn("stat_1416406066", str(query))
        self.assertEqual(
            query["filters"]["equipment_filters"]["filters"]["spirit"],
            {"min": 135, "max": 145},
        )

    def test_separate_magic_and_rare_prices(self):
        target = parse_item(TEXT.replace("暴怒權杖", "雜響權杖"))
        entries = [
            row(j + offset, base, price, magic, level)
            for offset, base, price, magic, level in [
                (0, "Omen Sceptre", 3, True, 4),
                (10, "Rattling Sceptre", 12, True, 4),
                (20, "Omen Sceptre", 6, False, 3),
                (30, "Rattling Sceptre", 9, False, 3),
            ]
            for j in range(3)
        ]
        entries.append(row(40, "Rattling Sceptre", 1, True, 4))
        result = estimate(
            market(entries),
            target,
            "Test",
            exclude_account="test40#7777",
            check_sceptre_bases=True,
        )
        self.assertEqual(result["selfFilter"]["excluded"], 1)
        review = result["baseReview"]
        self.assertNotIn("3", review["magic"]["byLevel"])
        blue = review["magic"]["byLevel"]["4"]["divine"]
        self.assertTrue(blue["checkRare"])
        self.assertEqual(blue["sameSingle"]["lowMedian"], 12)
        self.assertEqual(blue["ordinarySingle"]["lowMedian"], 3)
        self.assertEqual(review["byCurrency"]["divine"]["premiumPct"], 50)
        self.assertEqual(result["estimate"]["recommended"], 9)
        # A high raw base does not raise a finished item with no rare premium.
        for e in entries:
            if e["item"]["rarity"] == "Rare":
                e["listing"]["price"]["amount"] = 6
        result = estimate(
            market(entries),
            target,
            "Test",
            exclude_account="test40#7777",
            check_sceptre_bases=True,
        )
        self.assertIsNone(result["baseReview"]["byCurrency"]["divine"]["premiumPct"])
        self.assertEqual(result["estimate"]["recommended"], 6)

    def test_one_expensive_secondary_mod_does_not_isolate_base(self):
        entries = [
            row(
                i,
                "Wrath Sceptre" if i < 3 else "Omen Sceptre",
                10 if i < 3 else 2,
                True,
            )
            for i in range(6)
        ]
        for entry in entries[:3]:
            entry["item"]["explicitMods"].append(
                "Minions have 47% increased maximum Life"
            )
        entries += [
            row(i + 10, name, 7)
            for i, name in enumerate(("Wrath Sceptre", "Omen Sceptre", "Stoic Sceptre"))
        ]
        result = estimate(
            market(entries), parse_item(TEXT), "Test", check_sceptre_bases=True
        )
        self.assertFalse(
            result["baseReview"]["magic"]["byLevel"]["3"]["divine"]["checkRare"]
        )
        self.assertEqual(
            result["baseReview"]["byCurrency"]["divine"]["selected"], "all"
        )
        self.assertEqual(result["sampleCount"], 3)
        self.assertEqual(result["estimate"]["recommended"], 7)
