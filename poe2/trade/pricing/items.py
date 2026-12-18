# SPDX-License-Identifier: GPL-3.0-only
"""Extract market attributes, independent of the owner's character and passives."""

import math
import re
from dataclasses import dataclass, field
from functools import lru_cache

from ...runtime import engine_dir
from ..listings import compact_listing, strip_markup
from ..query import as_list, as_obj
from .bases import BASE_ROLLS
from .input import catalogue, dictionary, identity, key, normalise

# Local weapon affixes already affect displayed DPS/APS/crit. Never count them twice.
EQUIPMENT = {
    "dps",
    "pdps",
    "edps",
    "aps",
    "crit",
    "ar",
    "ev",
    "es",
    "ward",
    "block",
    "spirit",
}
DEFENCES = {"ar", "ev", "es", "ward"}
CASTERS = {"weapon.wand", "weapon.staff", "weapon.sceptre", "armour.focus"}
PSEUDOS = {
    "life": "total_life",
    "mana": "total_mana",
    "str": "total_strength",
    "dex": "total_dexterity",
    "int": "total_intelligence",
    "eleRes": "total_elemental_resistance",
    "chaosRes": "total_chaos_resistance",
    "move": "increased_movement_speed",
}
# Typical useful magnitudes, only used to choose which dimensions to search.
REFERENCE = {
    "life": 110,
    "mana": 100,
    "str": 35,
    "dex": 35,
    "int": 35,
    "move": 25,
    "ar": 500,
    "ev": 500,
    "es": 200,
    "ward": 100,
    "block": 30,
    "spirit": 40,
    "attackSpeed": 15,
    "castSpeed": 20,
    "critBonus": 25,
    "critDamage": 35,
    "attackCritDamage": 30,
    "critChance": 35,
    "spellCrit": 45,
    "attackCrit": 35,
    "spellDamage": 80,
    "minionDamage": 70,
    "rarity": 25,
    "bowDamage": 40,
    "elementalAttacks": 55,
    "projectileDamage": 30,
    "manaRegen": 100,
    "incES": 40,
    "accuracy": 300,
    "flatES": 50,
    "flatArmour": 200,
    "flatEvasion": 200,
    "flatCrit": 2,
    "chaosRes": 15,
    "eleRes": 55,
}
STAT_NAMES = {
    3771516363: "physicalReduction",
    681332047: "attackSpeed",
    2891184298: "castSpeed",
    2694482655: "critBonus",
    3556824919: "critDamage",
    3714003708: "attackCritDamage",
    587431675: "critChance",
    737908626: "spellCrit",
    2194114101: "attackCrit",
    2974417149: "spellDamage",
    1589917703: "minionDamage",
    1798257884: "allyDamage",
    770672621: "minionLife",
    1250712710: "allyCritChance",
    3057012405: "allyCritBonus",
    1998951374: "allyAttackSpeed",
    289128254: "allyCastSpeed",
    3850614073: "allyEleRes",
    4010677958: "allyLifeRegen",
    3917489142: "rarity",
    1241625305: "bowDamage",
    387439868: "elementalAttacks",
    1839076647: "projectileDamage",
    789117908: "manaRegen",
    2482852589: "incES",
    803737631: "accuracy",
    3885405204: "extraArrows",
    1200678966: "quiverBonus",
    3032590688: "flatPhysical",
    4067062424: "flatCold",
    1573130764: "flatFire",
    1754445556: "flatLightning",
    674553446: "flatChaos",
    3291658075: "coldDamage",
    3962278098: "fireDamage",
    2231156303: "lightningDamage",
    736967255: "chaosDamage",
    3141070085: "elementalDamage",
    3398787959: "extraChaos",
    2505884597: "extraCold",
    4283407333: "level:All",
    518292764: "flatCrit",
    2144192055: "flatEvasion",
    809229260: "flatArmour",
    1978899297: "maxEleRes",
    3015669065: "extraFire",
    3278136794: "extraLightning",
    4019237939: "extraPhysical",
}
SIMPLE = {
    "# to maximum Life": "life",
    "# to maximum Mana": "mana",
    "# to Spirit": "spirit",
    "# to maximum Energy Shield": "flatES",
    "#% increased Movement Speed": "move",
    "# to Strength": "str",
    "# to Intelligence": "int",
    "# to Dexterity": "dex",
    "#% to Chaos Resistance": "chaosRes",
    "#% to all Elemental Resistances": "allRes",
    "#% to Fire Resistance": "eleRes",
    "#% to Cold Resistance": "eleRes",
    "#% to Lightning Resistance": "eleRes",
    "# to all Attributes": "allAttr",
    "Repeatable Attacks have #% chance to Repeat an additional time": "repeat",
    "可重複攻擊有#%機率額外重複一次": "repeat",
    "#% to all maximum Resistances": "maxEleRes",
    "#% to Fire and Cold Resistances": "doubleRes",
    "#% to Fire and Lightning Resistances": "doubleRes",
    "#% to Cold and Lightning Resistances": "doubleRes",
}
PROPERTIES = {
    "Physical Damage": "physical",
    "Elemental Damage": "elemental",
    "Fire Damage": "fire",
    "Cold Damage": "cold",
    "Lightning Damage": "lightning",
    "Chaos Damage": "chaos",
    "Attacks per Second": "aps",
    "Critical Hit Chance": "crit",
    "Critical Strike Chance": "crit",
    "Armour": "ar",
    "Evasion Rating": "ev",
    "Evasion": "ev",
    "Energy Shield": "es",
    "Runic Ward": "ward",
    "Chance to Block": "block",
    "Block Chance": "block",
    "Spirit": "spirit",
    "Quality": "quality",
    "DPS": "dps",
    "Physical DPS": "pdps",
    "Elemental DPS": "edps",
    "物理傷害": "physical",
    "元素傷害": "elemental",
    "火焰傷害": "fire",
    "冰冷傷害": "cold",
    "閃電傷害": "lightning",
    "混沌傷害": "chaos",
    "每秒攻擊次數": "aps",
    "暴擊率": "crit",
    "暴擊機率": "crit",
    "護甲": "ar",
    "護甲值": "ar",
    "閃避值": "ev",
    "閃避": "ev",
    "能量護盾": "es",
    "格擋率": "block",
    "格擋機率": "block",
    "格檔機率": "block",  # Common OCR substitution for 擋.
    "精魂": "spirit",
    "品質": "quality",
    "符文保護": "ward",
}
PROPERTY_KEYS = {key(k): v for k, v in PROPERTIES.items()}
DAMAGE = {"physical", "elemental", "fire", "cold", "lightning", "chaos"}
NUM = re.compile(r"\d+(?:\.\d+)?")
ROLL = re.compile(r"\{\d*[^}]*\}")
NORMAL = str.maketrans({"，": ",", "％": "%", "＋": "+", "−": "-"})


def signature(line):
    return key(NUM.sub("#", line.translate(NORMAL))).replace("+#", "#")


@lru_cache(maxsize=1)
def stat_index():
    """Map English and Chinese lines to the installed Trade2 stat ids."""
    by_line = {signature(k): (v, None) for k, v in SIMPLE.items()}
    trade = (engine_dir() / "PoE2/Data/TradeSiteStats.lua").read_text(encoding="utf-8")
    for number, text in re.findall(
        r'\["id"\] = "explicit\.stat_(\d+)",\s*\["text"\] = "([^"]+)"', trade
    ):
        label = STAT_NAMES.get(int(number))
        skill = re.fullmatch(r"# to Level of all (.+) Skills", text)
        animal = re.fullmatch(
            r"Possessed by Spirit Of The (.+) for # seconds on use", text
        )
        if skill:
            label = "level:" + skill[1]
        if animal:
            label = "spirit:" + animal[1]
        if not label and (text.count("#") != 1 or len(text) > 95):
            continue
        by_line.setdefault(signature(text), (label or text, "explicit.stat_" + number))
    by_line[signature("Bow Attacks fire # additional Arrow")] = (
        "extraArrows",
        "explicit.stat_3885405204",
    )
    # The live bow modifier is newer than the bundled trade data. This is
    # a percentage, separate from the older fixed additional arrow count.
    for line in (
        "Bow Attacks have #% Surpassing chance to fire an additional Projectile",
        "弓攻擊擁有#%滿溢機率發射一個額外投射物",
    ):
        by_line[signature(line)] = ("bowProjectileChance", "explicit.stat_2463230181")
    by_line[signature("額外#%物理傷害減免")] = (
        "physicalReduction",
        "explicit.stat_3771516363",
    )
    # Current TW tooltips sometimes put the number before the skill family.
    for en, zh in {
        "Attack": "攻擊",
        "Minion": "召喚物",
        "Projectile": "投射物",
        "Melee": "近戰",
        "Spell": "法術",
        "Cold Spell": "冰冷法術",
        "Fire Spell": "火焰法術",
        "Lightning Spell": "閃電法術",
        "Physical Spell": "物理法術",
        "Chaos Spell": "混沌法術",
    }.items():
        entry = by_line.get(signature(f"# to Level of all {en} Skills"))
        if entry:
            by_line[signature(f"#全部{zh}技能等級")] = entry
    for en, zh in dictionary("stats"):
        match = by_line.get(signature(ROLL.sub("#", en)))
        if match and "#" in ROLL.sub("#", zh):
            by_line.setdefault(signature(ROLL.sub("#", zh)), match)
    return by_line


@dataclass
class Item:
    base: str
    category: str
    name: str = ""
    corrupted: bool = False
    mirrored: bool = False
    sanctified: bool = False
    values: dict = field(default_factory=dict)
    ids: dict = field(default_factory=dict)
    ignored: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    panel: dict = field(default_factory=dict)
    intrinsic: dict = field(default_factory=dict)

    @property
    def attack(self):
        return self.category.startswith("weapon.") and self.category not in CASTERS

    @property
    def minion_sceptre(self):
        return (
            not self.name
            and self.category == "weapon.sceptre"
            and "level:Minion" in self.values
        )

    def add_mod(self, line):
        line = re.sub(r"(?<=\d)\([+-]?[\d.]+[-–][\d.]+\)", "", line)
        line = re.sub(r"^(?:\{[^}]+\})+", "", line)
        line = re.sub(
            r"\s*\((?:rune|implicit|enchant|fractured|desecrated|crafted|符文|固定)\)$",
            "",
            line,
            flags=re.IGNORECASE,
        ).strip()
        if line.lower().startswith(("bonded:", "綁定:", "羈絆:")):
            return
        pair = stat_index().get(signature(line))
        nums = [float(x) for x in NUM.findall(line)]
        if not pair or not nums:
            if self.attack and re.fullmatch(
                r"Adds .+ [a-z]+ damage|[0-9.]+% increased Physical Damage",
                line,
                re.IGNORECASE,
            ):
                return
            if nums and not re.match(
                r"^(?:[\w ]+:|需求|物品等級|需要|等級|Rarity|Quality|目前|持續|每次使用)",
                line,
                re.IGNORECASE,
            ):
                self.ignored.append(line)
            return
        label, stat_id = pair
        if "#" in label and not self.name:
            self.ignored.append(line)
            return
        if self.attack and label in {"attackSpeed", "critChance", "flatCrit"}:
            return
        if label in {
            "flatES",
            "incES",
            "flatArmour",
            "flatEvasion",
        } and self.category.startswith("armour."):
            return
        val = sum(nums) / len(nums)
        if line.startswith("-"):
            val = -val
        if label == "allAttr":
            for attr in ("str", "int", "dex"):
                self.values[attr] = self.values.get(attr, 0) + val
            return
        if label == "allRes":
            label, val = "eleRes", val * 3
        if label == "doubleRes":
            label, val = "eleRes", val * 2
        roll = BASE_ROLLS.get(self.base)
        if not self.name and roll and label == roll[0] and roll[1] <= val <= roll[2]:
            self.intrinsic.setdefault(label, val)
        self.values[label] = self.values.get(label, 0) + val
        if stat_id:
            self.ids[label] = stat_id

    def properties(self, props):
        """Trade indexes 20%-quality potential for ordinary equipment, not just current rolls."""
        vals = self.values
        if self.category == "weapon.sceptre" and "spirit" in props:
            # The percentage is local and already included in the panel.
            self.ignored = [
                line
                for line in self.ignored
                if signature(line)
                not in {signature("#% increased Spirit"), signature("增加#%精魂")}
            ]
        quality = props.get("quality", 0)
        self.panel = props.copy()
        factor = (
            1
            if self.corrupted or self.mirrored or self.sanctified or quality >= 20
            else 120 / (100 + quality)
        )
        for k in DEFENCES:
            if k in props:
                props[k] = round(props[k] * factor)
        if self.attack and "aps" in props and DAMAGE.intersection(props):
            phys = props.get("physical", 0) * factor
            ele = props.get(
                "elemental", sum(props.get(k, 0) for k in ("cold", "fire", "lightning"))
            )
            self.panel["dps"] = round(
                (props.get("physical", 0) + ele + props.get("chaos", 0)) * props["aps"],
                2,
            )
            for k, avg in (
                ("pdps", phys),
                ("edps", ele),
                ("dps", phys + ele + props.get("chaos", 0)),
            ):
                if avg:
                    props.setdefault(k, round(avg * props["aps"], 2))
        vals.update({k: v for k, v in props.items() if k in EQUIPMENT})
        self.values = {k: v for k, v in vals.items() if v > 0}
        if self.name == "Rite of Passage":
            self.values = {
                k: v for k, v in self.values.items() if k.startswith("spirit:")
            }


def read_property(props, name, value):
    code = PROPERTY_KEYS.get(key(name))
    if not code:
        return False
    if code in DAMAGE:
        ranges = re.findall(r"(\d+)\s*(?:[-–—~至到]|to)\s*(\d+)", value)
        if ranges:
            props[code] = sum((int(lo) + int(hi)) / 2 for lo, hi in ranges)
    elif num := NUM.search(value):
        props[code] = float(num[0])
    return True


def parse_item(text, warnings=()):
    lines = normalise(text)
    base, cat, title, rarity = identity(lines)
    item = Item(base, cat, title, warnings=list(warnings))
    if not rarity:
        item.warnings.append("無稀有度欄，依底材及名稱按稀有裝備搜尋。")
    props = {}
    for line in lines:
        # OCR may lose the colon between a panel label and the number.
        if ":" not in line and (pos := NUM.search(line)):
            label = line[: pos.start()].strip(" +")
            if key(label) in PROPERTY_KEYS:
                line = label + ":" + line[pos.start() :]
        if key(line) in {
            "corrupted",
            "已汙染",
            "已污染",
            "已腐化",
            "已腐敗",
            "twicecorrupted",
        }:
            item.corrupted = True
        elif key(line) in {"mirrored", "已複製", "已复制"}:
            item.mirrored = True
        elif key(line) in {"sanctified", "已聖化", "已圣化"}:
            item.sanctified = True
        elif ":" in line and read_property(props, *line.split(":", 1)):
            continue
        else:
            item.add_mod(line)
    if (
        item.attack
        and "dps" not in props
        and ("aps" not in props or not DAMAGE.intersection(props))
    ):
        if not any(s.startswith("Implicits:") for s in lines):
            raise ValueError("缺少武器面板，請核對傷害區間、每秒攻擊次數或提供 DPS。")
        from ...engine import open_engine

        with open_engine() as rpc:
            stats = rpc("trade_weapon_stats", raw=text)
        if not stats.get("dps"):
            raise ValueError("PoB2 無法讀取武器，請提供面板傷害及攻速。")
        props.update(stats)
        item.warnings.append("缺少面板，使用 PoB2 依底材與詞綴試算武器數值。")
    # Older translations swap the two bow names. Use the repeat implicit
    # to disambiguate when it is present on a Chinese tooltip.
    if base == "Greatbow" and "巨弓" in lines and "repeat" in item.values:
        item.base = "Double Limb Bow"
        item.intrinsic["repeat"] = item.values["repeat"]
    item.properties(props)
    for line in item.ignored:
        if re.search(r"to level of all|技能等[級级]|技能層級", line, re.IGNORECASE):
            raise ValueError(
                f"無法確認技能等級詞綴「{line}」，請核對原圖或提供英文文字。"
            )
    if item.name == "Rite of Passage" and (
        len(item.values) != 1 or not 10 <= next(iter(item.values.values())) <= 20
    ):
        raise ValueError("儀式通道須辨識出唯一的動物種類及 10 至 20 秒附身時間。")
    if item.attack and (
        "dps" not in item.values
        or item.values.get("aps", 1) > 10
        or item.values.get("crit", 1) > 100
    ):
        raise ValueError("武器面板數值不合理，請核對傷害、攻速及暴擊率的小數點。")
    if any(not math.isfinite(v) or v > 1e7 for v in item.values.values()):
        raise ValueError("裝備數值過大，請核對輸入。")
    if not item.values and not item.name:
        raise ValueError("沒有可用的關鍵詞綴或面板數字，請改用完整物品文字。")
    return item


def listing_item(entry):
    data = as_obj(entry.get("item"))
    row = compact_listing(entry)
    item = Item(
        row.base_type,
        catalogue()[2].get(row.base_type, ""),
        data.get("name", "") if row.rarity.lower() == "unique" else "",
        row.corrupted,
        bool(data.get("mirrored")),
        bool(data.get("sanctified")),
    )
    for mod in row.mods:
        item.add_mod(mod)
    props = {}
    for raw in as_list(data.get("properties")):
        prop = as_obj(raw)
        values = [
            str(v[0]) for v in as_list(prop.get("values")) if isinstance(v, list) and v
        ]
        read_property(props, strip_markup(str(prop.get("name", ""))), ", ".join(values))
    item.properties(props)
    for k, v in as_obj(data.get("extended")).items():
        if k in EQUIPMENT and type(v) in (int, float) and v > 0:
            item.values[k] = v
    return item
