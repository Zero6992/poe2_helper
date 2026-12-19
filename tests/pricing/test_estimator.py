# SPDX-License-Identifier: GPL-3.0-only
"""No live prices, user files or external OCR models required."""

import io
import json
import math
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx

from poe2.__main__ import parse_args, run
from poe2.trade.client import RateLimitedError, Trade2Client
from poe2.trade.pricing import estimate
from poe2.trade.pricing.bases import reason
from poe2.trade.pricing.input import read_input
from poe2.trade.pricing.items import parse_item
from poe2.trade.pricing.ranking import price_band
from poe2.trade.pricing.search import search_body, similarity

BOW = """Item Class: Bows
Rarity: Rare
Test Wind
Double Limb Bow
--------
Quality: +20% (augmented)
Physical Damage: 100-200 (augmented)
Elemental Damage: 10-30, 1-59 (augmented)
Critical Hit Chance: 7.25%
Attacks per Second: 1.50
--------
120% increased Physical Damage
Adds 10 to 30 Cold Damage
15% increased Attack Speed
+3 to Level of all Projectile Skills
+25% to Critical Damage Bonus"""
RING = """Rarity: Rare
Test Loop
Gold Ring
+100 to maximum Life
+15% to all Elemental Resistances
+25% to Lightning Resistance"""
OWL = """儀式通道
黃金護符
護符
持續 1 秒
使用時會被貓頭鷹之魂附身，持續 12 秒"""


def listing(i, amount=30, cur="divine", seller=None, roll=12, animal="Owl"):
    return {
        "id": str(i),
        "listing": {
            "account": {"name": seller or f"player{i}"},
            "price": {"amount": amount, "currency": cur},
        },
        "item": {
            "verified": True,
            "rarity": "Unique",
            "name": "Rite of Passage",
            "baseType": "Golden Charm",
            "typeLine": "Golden Charm",
            "explicitMods": [
                {
                    "description": f"[PlayerPossessed|Possessed] by [Test|Spirit Of The {animal}] for {roll} seconds on use"
                }
            ],
        },
    }


def mock_client(rows):
    client = Mock()
    client.search.return_value = {"id": "test", "result": [x["id"] for x in rows]}
    client.fetch.return_value = rows
    return client


def ring_listing(i, base, price, currency="divine"):
    row = listing(i, price, currency)
    row["item"].update(
        rarity="Rare",
        name="Example",
        baseType=base,
        typeLine=base,
        explicitMods=[
            "+100 to maximum Life",
            "+35% to Fire Resistance",
            "+35% to Cold Resistance",
        ],
    )
    return row


class InputTests(unittest.TestCase):
    def test_weapon_panel_not_double_counted(self):
        item = parse_item(BOW)
        self.assertEqual(
            item.values,
            {
                "dps": 300,
                "aps": 1.5,
                "crit": 7.25,
                "pdps": 225,
                "edps": 75,
                "level:Projectile": 3,
                "critBonus": 25,
            },
        )
        for tier in range(3):
            q = search_body(item, tier, "divine")["query"]
            stats = {f["id"]: f["value"] for f in q["stats"][0]["filters"]}
            self.assertEqual(stats["explicit.stat_1202301673"], {"min": 3, "max": 3})
            interval = q["filters"]["equipment_filters"]["filters"]["dps"]
            self.assertLess(interval["min"], 300)
            self.assertGreater(interval["max"], 300)
            self.assertNotIn("name", q)
        self.assertIn("explicit.stat_2694482655", str(search_body(item, 0, "auto")))
        for other in [
            BOW.replace("+3 to", "+2 to"),
            BOW.replace("7.25", "5.00"),
            BOW.replace("+25%", "+2%"),
            BOW + "\nCorrupted",
            BOW.replace("1.50", "1.90"),
        ]:
            self.assertIsNone(similarity(item, parse_item(other), 2))

    def test_native_weapon_stats_for_pob_text(self):
        item = parse_item(
            "Rarity: Rare\nTest Leaf\nCrude Bow\nQuality: 20\nImplicits: 0\n25% increased Physical Damage"
        )
        self.assertGreater(item.values["dps"], 0)
        self.assertIn("PoB2", item.warnings[0])

    def test_missing_colons_and_stat_guard(self):
        text = "測試弓\nDouble Limb Bow\n物理傷害100-150\n元素傷害10-20, 2-18\n暴擊率7.50%\n每秒攻擊次數1.5\n全部投射物技能等級+3"
        item = parse_item(text)
        self.assertEqual(item.panel["dps"], 225)
        self.assertEqual(item.values["dps"], 262.5)
        self.assertEqual(item.values["level:Projectile"], 3)
        with self.assertRaisesRegex(ValueError, "技能等級"):
            parse_item(text.replace("投射物", "未辨識"))

    def test_quiver_alternate_flat_damage(self):
        prefix = "Rarity: Rare\nTest\nVisceral Quiver\n16% increased Attack Speed\nAdds 8 to 12 Physical Damage to Attacks\n"
        item = parse_item(prefix + "Adds 10 to 20 Cold damage to Attacks")
        other = parse_item(prefix + "Adds 1 to 29 Lightning damage to Attacks")
        self.assertIsNone(similarity(item, other, 0))
        self.assertIsNotNone(similarity(item, other, 2))
        self.assertIsNone(similarity(item, parse_item(prefix), 2))

    def test_boots_zh_and_quality(self):
        item = parse_item(
            "稀有度：稀有\n測試\nCavalry Boots\n品質：+0%\n閃避值：250\n增加 30% 移動速度\n+120 最大生命\n+24% 火焰抗性\n+12% 全元素抗性"
        )
        self.assertEqual(
            item.values, {"ev": 300, "move": 30, "life": 120, "eleRes": 60}
        )
        self.assertEqual(item.panel["ev"], 250)
        q = search_body(item, 1, "auto")["query"]
        self.assertEqual(
            q["filters"]["type_filters"]["filters"]["category"]["option"],
            "armour.boots",
        )
        self.assertIn("pseudo.pseudo_increased_movement_speed", str(q))
        self.assertIn("pseudo.pseudo_total_elemental_resistance", str(q))

    def test_other_slots(self):
        for base, line, k, want in [
            ("Attuned Wand", "+4 to Level of all Spell Skills", "level:Spell", 4),
            ("Visceral Quiver", "Adds 10 to 18 Cold damage to Attacks", "flatCold", 14),
            ("Gold Amulet", "+33 to Spirit", "spirit", 33),
            ("Heavy Belt", "+25 to Strength", "str", 25),
            ("Plumed Cap", "Evasion Rating: 400", "ev", 480),
            ("Sapphire Ring", "+12% to Fire and Cold Resistances", "eleRes", 24),
            ("Gold Ring", "+10 to all Attributes\n+25 to Intelligence", "int", 35),
        ]:
            with self.subTest(base=base):
                item = parse_item(f"Rarity: Rare\nSample Name\n{base}\n{line}")
                self.assertEqual(item.values[k], want)
        self.assertEqual(parse_item(RING).values["eleRes"], 70)

    def test_ocr_with_a_missing_glyph(self):
        rows = [([], s, 0.93) for s in OWL.replace("貓頭鷹", "頭鷹").splitlines()]
        ocr = Mock(return_value=(rows, None))
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(
                sys.modules,
                {
                    "rapidocr_onnxruntime": types.SimpleNamespace(
                        RapidOCR=lambda **opts: ocr
                    ),
                    "opencc": types.SimpleNamespace(
                        OpenCC=lambda lang: types.SimpleNamespace(convert=lambda x: x)
                    ),
                },
            ),
        ):
            path = Path(tmp) / "tooltip.png"
            path.touch()
            item = parse_item(*read_input(str(path)))
            self.assertEqual(item.values, {"spirit:Owl": 12})
            self.assertTrue(any("貓頭鷹" in s for s in item.warnings))
        self.assertEqual(
            parse_item(OWL.replace("貓頭鷹", "貓")).values, {"spirit:Cat": 12}
        )

    def test_unsafe_or_incomplete_input(self):
        for text in (
            "",
            RING + "\n" + RING,
            RING + "\nUnidentified",
            OWL.replace("貓頭鷹", "未知"),
            OWL.replace("12", "122"),
            "Rarity: Rare\nFake\nCrude Bow\n+20 to Strength",
            BOW.replace("1.50", "150"),
            "Rarity: Rare\nTest\nBad Base\n+100 to maximum Life",
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_item(text)

    def test_cli_offline(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("poe2.__main__.config_dir", return_value=Path(tmp)),
            patch.dict("os.environ", POB2_TRADE_ACCOUNT=""),
            patch("sys.stdin", types.SimpleNamespace(buffer=io.BytesIO(OWL.encode()))),
            patch.object(Trade2Client, "search") as request,
        ):
            result = run(parse_args(["price", "-", "--league", "Test", "--dry-run"]))
            request.assert_not_called()
        self.assertEqual(result["item"]["name"], "Rite of Passage")
        self.assertFalse(result["selfFilter"]["accountConfigured"])
        self.assertEqual(len(result["searches"]), 3)
        self.assertIn("explicit.stat_300107724", str(result["searches"][0]["body"]))
        for rate in (math.nan, math.inf, 0, -1):
            with self.assertRaises(ValueError):
                estimate(None, parse_item(OWL), "Test", ex_per_div=rate, dry_run=True)

    def test_private_account_sources(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("poe2.__main__.config_dir", return_value=Path(tmp)),
            patch.dict("os.environ", POB2_TRADE_ACCOUNT="") as env,
            patch("poe2.__main__.estimate", return_value={}) as quote,
        ):
            path = Path(tmp) / "test.txt"
            path.write_text(OWL, encoding="utf-8")
            (Path(tmp) / "trade-account").write_text(
                "local#0001\n", encoding="utf-8-sig"
            )
            args = ["price", str(path), "--league", "Test", "--dry-run"]
            run(parse_args(args))
            self.assertEqual(quote.call_args.kwargs["exclude_account"], "local#0001")
            env["POB2_TRADE_ACCOUNT"] = "env#0002"
            run(parse_args(args))
            self.assertEqual(quote.call_args.kwargs["exclude_account"], "env#0002")
            run(
                parse_args(
                    args
                    + [
                        "--exclude-account",
                        "cli#0003",
                        "--exclude-id",
                        "a",
                        "--exclude-id",
                        "b",
                    ]
                )
            )
            self.assertEqual(quote.call_args.kwargs["exclude_account"], "cli#0003")
            self.assertEqual(quote.call_args.kwargs["exclude_ids"], ["a", "b"])

    def test_special_base_search_plan(self):
        self.assertIsNone(reason(parse_item(OWL)))
        self.assertIsNone(reason(parse_item(RING)))
        self.assertIsNotNone(
            reason(parse_item(BOW.replace("Double Limb Bow", "Dualstring Bow")))
        )
        bow = parse_item(
            BOW + "\nRepeatable Attacks have 23% chance to Repeat an additional time"
        )
        r = estimate(None, bow, "Test", dry_run=True)
        self.assertEqual(r["baseReview"]["reason"], "額外重複攻擊")
        self.assertEqual({q["scope"] for q in r["searches"]}, {"same", "ordinary"})
        for q in r["searches"]:
            query = q["body"]["query"]
            if q["scope"] == "same":
                self.assertEqual(query["type"], "Double Limb Bow")
            else:
                self.assertNotIn("type", query)
                self.assertIn("weapon.bow", str(query))
                self.assertIn("explicit.stat_1202301673", str(query))
        self.assertEqual(bow.values["repeat"], 23)

    def test_base_rolls_are_not_explicit_filters(self):
        for base, line, stat, label, implicit, explicit in [
            (
                "Primed Quiver",
                "{}% increased Attack Speed",
                "681332047",
                "attackSpeed",
                9,
                16,
            ),
            (
                "Visceral Quiver",
                "{}% increased Critical Hit Chance for Attacks",
                "2194114101",
                "attackCrit",
                24,
                35,
            ),
            ("Solar Amulet", "+{} to Spirit", "3981240776", "spirit", 14, 40),
        ]:
            with self.subTest(base=base):
                text = f"Rarity: Rare\nTest Item\n{base}\n{line.format(implicit)}\n+20 to Dexterity"
                r = estimate(None, parse_item(text), "Test", dry_run=True)
                self.assertNotIn("explicit.stat_" + stat, str(r["searches"]))
                item = parse_item(text + "\n" + line.format(explicit))
                self.assertEqual(item.values[label], implicit + explicit)
                self.assertEqual(item.intrinsic[label], implicit)
                for plan in estimate(None, item, "Test", dry_run=True)["searches"]:
                    if plan["tier"]:
                        continue
                    filters = plan["body"]["query"]["stats"][0]["filters"]
                    value = next(
                        f["value"]
                        for f in filters
                        if f["id"] == "explicit.stat_" + stat
                    )
                    self.assertAlmostEqual((value["min"] + value["max"]) / 2, explicit)

    def test_localized_bases_and_defence_family(self):
        bow = parse_item(
            BOW.replace("Double Limb Bow", "巨弓") + "\n可重複攻擊有20%機率額外重複一次"
        )
        self.assertEqual(bow.base, "Double Limb Bow")
        self.assertEqual(bow.intrinsic["repeat"], 20)
        helmet = "稀有度：稀有\n測試\n羽毛便帽\n+150 最大生命"
        item = parse_item(helmet)
        self.assertEqual(item.base, "Plumed Cap")
        self.assertIsNotNone(
            similarity(item, parse_item(helmet.replace("羽毛便帽", "Felt Cap")), 1)
        )
        self.assertIsNone(
            similarity(item, parse_item(helmet.replace("羽毛便帽", "Iron Crown")), 1)
        )
        self.assertIsNotNone(
            reason(parse_item(helmet.replace("羽毛便帽", "Runeforged Freebooter Cap")))
        )


class MarketTests(unittest.TestCase):
    def test_similar_lower_asks_survive_crowded_divine_prices(self):
        rows = [ring_listing(i, "Gold Ring", 1) for i in range(15)]
        for n, price in enumerate([20, 25, 30]):
            entry = ring_listing(15 + n, "Gold Ring", price, "exalted")
            entry["item"]["explicitMods"][0] = "+92 to maximum Life"
            rows.append(entry)
        r = estimate(mock_client(rows), parse_item(RING), "Test", ex_per_div=80)
        self.assertEqual(r["sampleCount"], 18)
        self.assertEqual(r["estimate"]["recommended"], 22)
        self.assertEqual(r["estimate"]["quick"], 19)
        self.assertEqual([m["price"] for m in r["comparables"][:3]], [20, 25, 30])

    def test_exclude_only_own_keep_identical_rolls(self):
        rows = [
            listing(1, 20, seller="Seller#0012"),
            listing(2, 30, seller="Seller#0013"),
            listing(3, 30),
            listing(4, 32),
        ]
        rows[3]["listing"].pop("account")
        item = parse_item(OWL)
        no_owner = estimate(mock_client(rows), item, "Test")
        self.assertEqual(no_owner["sampleCount"], 4)
        self.assertEqual(no_owner["selfFilter"]["excluded"], 0)
        r = estimate(mock_client(rows), item, "Test", exclude_account=" seller#0012 ")
        self.assertEqual(
            r["selfFilter"], {"accountConfigured": True, "idCount": 0, "excluded": 1}
        )
        self.assertEqual({x["id"] for x in r["comparables"]}, {"2", "3", "4"})
        self.assertEqual(r["estimate"]["recommended"], 30)
        self.assertNotIn("seller#", json.dumps(r).lower())
        self.assertNotIn("baseReview", r)

    def test_explicit_ids_excluded_once_across_queries(self):
        rows = [listing("mineA", 1), listing(2, 1, "exalted"), listing(3)]
        rows[1]["item"]["id"] = "mineB"
        r = estimate(
            mock_client(rows),
            parse_item(OWL),
            "Test",
            ex_per_div=80,
            exclude_ids=["mineA", "mineB", "mineB", " "],
        )
        self.assertEqual(
            r["selfFilter"], {"accountConfigured": False, "idCount": 2, "excluded": 2}
        )
        self.assertEqual([x["id"] for x in r["comparables"]], ["3"])
        self.assertIsNone(r["estimate"])
        self.assertNotIn("mine", json.dumps(r))

    def test_base_premium_needs_market_evidence(self):
        item = parse_item(RING.replace("Gold Ring", "Breach Ring"))
        for prices, expected, premium in [
            ([50, 50, 51], 50, 150),
            ([21, 21, 22], 20, None),
            ([20, 27, 29], 20, None),
            ([15, 15, 16], 15, None),
            ([50, 50], 20, None),
        ]:
            with self.subTest(prices=prices):
                same = [ring_listing(i, "Breach Ring", p) for i, p in enumerate(prices)]
                normal = [ring_listing(i + 4, "Gold Ring", 20) for i in range(3)]
                rows = (
                    same
                    + normal
                    + [
                        ring_listing(8, "Unset Ring", 1),
                        ring_listing(9, "Breach Ring", 1),
                    ]
                )
                r = estimate(mock_client(rows), item, "Test", exclude_ids=["9"])
                review = r["baseReview"]["byCurrency"]["divine"]
                self.assertEqual(review["sameBase"]["sampleCount"], len(prices))
                self.assertEqual(review["ordinary"]["sampleCount"], 3)
                self.assertEqual(review["premiumPct"], premium)
                self.assertEqual(r["estimate"]["recommended"], expected)
                self.assertEqual(r["selfFilter"]["excluded"], 1)
                self.assertEqual(
                    {m["base"] for m in r["comparables"]},
                    {"Gold Ring" if expected == 20 else "Breach Ring"},
                )

    def test_no_cross_currency_or_unrelated_premium(self):
        same = [ring_listing(i, "Breach Ring", 1) for i in range(3)]
        normal = [ring_listing(i + 3, "Gold Ring", 40, "exalted") for i in range(3)]
        item = parse_item(RING.replace("Gold Ring", "Breach Ring"))
        result = estimate(mock_client(same + normal), item, "Test")
        for comparison in result["baseReview"]["byCurrency"].values():
            self.assertIsNone(comparison["premiumPct"])
        converted = estimate(mock_client(same + normal), item, "Test", ex_per_div=80)
        self.assertEqual(
            converted["baseReview"]["byCurrency"]["exalted"]["premiumPct"], 100
        )
        r = estimate(mock_client(same + normal), parse_item(RING), "Test")
        self.assertNotIn("baseReview", r)
        self.assertEqual(r["sampleCount"], 3)
        self.assertEqual(r["otherCurrencies"], {})

    def test_query_fetch_dedup_and_outlier(self):
        rows = [
            listing(1, 2),
            listing(2, 30, seller="same"),
            listing(3, 30, seller="same"),
            listing(4, 30),
            listing(5, 32),
            listing(6, 1, animal="Cat"),
            listing(7, 2, roll=20),
            listing(8, -3),
            listing(9, 2, "exalted"),
            listing(10, 1),
            listing(11, 1),
            listing(12, 1),
            listing(13, 1),
            listing(14, 1),
            listing(15, 1),
            listing(16, 1),
        ]
        for i, change in enumerate(
            (
                {"verified": False},
                {"corrupted": True},
                {"mirrored": True},
                {"sanctified": True},
                {"name": "Other"},
                {"baseType": "Gold Ring"},
                {"identified": False},
            ),
            start=9,
        ):
            rows[i]["item"].update(change)

        def handler(r):
            if r.method == "POST":
                q = json.loads(r.content)["query"]
                self.assertEqual(q["status"]["option"], "securable")
                self.assertEqual(
                    q["stats"][0]["filters"][0]["value"], {"min": 12, "max": 12}
                )
                return httpx.Response(
                    200, json={"id": "test", "result": [e["id"] for e in rows]}
                )
            ids = r.url.path.split("/")[-1].split(",")
            return httpx.Response(
                200,
                json={"result": [e for e in rows if e["id"] in ids] + [listing(99, 1)]},
            )

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("poe2.trade.limits.state_dir", return_value=Path(tmp)),
            Trade2Client(transport=httpx.MockTransport(handler), cookie="") as c,
        ):
            result = estimate(c, parse_item(OWL), "Test", "divine")
        self.assertEqual(result["sampleCount"], 4)
        self.assertEqual(result["estimate"]["recommended"], 30)
        self.assertEqual(result["estimate"]["quick"], 29)
        self.assertEqual(result["estimate"]["excludedLow"], [2])
        self.assertNotIn("same", json.dumps(result))
        self.assertEqual(len(result["searches"]), 1)

    def test_relax_but_avoid_bad_comparables(self):
        client = mock_client(
            [
                listing(1, 30),
                listing(2, 30, roll=13),
                listing(3, 32, roll=11),
                listing(4, 5, animal="Cat"),
                listing(5, 99, roll=20),
            ]
        )
        r = estimate(client, parse_item(OWL), "Test")
        self.assertEqual(r["sampleCount"], 3)
        self.assertEqual(client.search.call_count, 2)
        self.assertEqual(r["confidence"], "低")
        self.assertEqual(r["estimate"]["recommended"], 30)

    def test_dual_currency_separate_searches(self):
        client = mock_client(
            [
                listing(1, 79, "exalted"),
                listing(2, 1),
                listing(3, 1),
                listing(4, 1, "chaos"),
            ]
        )
        r = estimate(client, parse_item(OWL), "Test", ex_per_div=80)
        self.assertEqual([s["currency"] for s in r["searches"]], ["exalted", "divine"])
        self.assertEqual(r["currency"], "exalted")
        self.assertEqual([s["price"] for s in r["comparables"]], [79, 80, 80])
        r = estimate(client, parse_item(OWL), "Test")
        self.assertIsNone(r["estimate"])
        self.assertEqual(r["currency"], "divine")
        self.assertEqual(r["otherCurrencies"]["exalted"]["sampleCount"], 1)
        self.assertIsNone(r["otherCurrencies"]["exalted"]["estimate"])

    def test_more_exact_matches_preferred(self):
        rows = [listing(i, 30) for i in range(3)] + [
            listing(i, 6, roll=10) for i in range(3, 10)
        ]
        client = mock_client(rows)
        result = estimate(client, parse_item(OWL), "Test")
        self.assertEqual(result["sampleCount"], 3)
        self.assertEqual(result["estimate"]["recommended"], 30)
        self.assertEqual(client.search.call_count, 1)

    def test_rare_base_relaxation_and_fetch_recheck(self):
        rows = []
        for i, base in enumerate(
            ["Topaz Ring", "Iron Ring", "Gold Ring", "Heavy Belt", "Gold Ring"]
        ):
            rows.append(ring_listing(i, base, 10))
        rows[-1]["item"]["explicitMods"].pop()
        result = estimate(mock_client(rows), parse_item(RING), "Standard")
        self.assertEqual(result["sampleCount"], 3)
        self.assertEqual({m["id"] for m in result["comparables"]}, {"0", "1", "2"})

    def test_sparse_wide_or_missing(self):
        for prices in [[], [50], [1, 4], [1, 3, 10], [1, 90, 91]]:
            result = estimate(
                mock_client([listing(i, v) for i, v in enumerate(prices)]),
                parse_item(OWL),
                "Test",
            )
            self.assertIsNone(result["estimate"])
            self.assertEqual(result["confidence"], "不足")
        for low in [0.1, 0.5, 1, 1.25, 2, 10, 30, 100]:
            band = price_band([{"price": low}] * 3)
            self.assertLessEqual(band["quick"], band["recommended"])
            self.assertGreaterEqual(band["quick"], low * 0.95)
            self.assertLessEqual(band["recommended"], low)

    def test_error_is_not_a_price(self):
        client = Mock()
        client.search.side_effect = RateLimitedError("retry")
        with self.assertRaisesRegex(RateLimitedError, "trade2/search"):
            estimate(client, parse_item(OWL), "Test")
        client.search.assert_called_once()
