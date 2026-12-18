# SPDX-License-Identifier: GPL-3.0-only
"""Offline tooltip OCR and names from the installed PoB2 data pack."""

import json
import re
import sys
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ...runtime import engine_dir

IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
CATEGORIES = {
    "Body Armour": "armour.chest",
    "Charm": "flask.charm",
    "Jewel": "jewel",
    "Warstaff": "weapon.warstaff",
    "Fishing Rod": "weapon.rod",
    "TrapTool": "weapon.trap",
}
for group, names in {
    "armour": "Helmet Gloves Boots Quiver Shield Focus Buckler",
    "accessory": "Belt Ring Amulet",
    "weapon": "Bow Crossbow Wand Staff Sceptre Claw Dagger Spear Flail Talisman",
}.items():
    for name in names.split():
        CATEGORIES[name] = f"{group}.{name.lower()}"
for hands in ("One", "Two"):
    for weapon in ("Sword", "Axe", "Mace"):
        CATEGORIES[f"{hands} Hand {weapon}"] = "weapon." + (hands + weapon).lower()


def read_input(source):
    if source == "-":
        return sys.stdin.buffer.read(65537).decode("utf-8-sig"), []
    path = Path(source)
    if path.suffix.lower() not in IMAGES:
        with path.open(encoding="utf-8-sig") as stream:
            return stream.read(65537), []
    try:
        from opencc import OpenCC
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as exc:
        raise ValueError(
            "圖片查價需要 python -m pip install -r requirements-ocr.txt"
        ) from exc
    if not path.is_file():
        raise ValueError(f"找不到圖片 {path}")
    ocr = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
    try:
        rows, _ = ocr(str(path), use_cls=False)
    except Exception as exc:
        raise ValueError("圖片讀取失敗，請改用單件物品截圖或遊戲複製文字。") from exc
    if not rows:
        raise ValueError("未讀取到文字，請裁切物品提示框或改貼遊戲文字。")
    convert = OpenCC("s2tw").convert
    lines, warnings = [], ["請核對 OCR 的底材、關鍵數字和腐化狀態。"]
    for _, text, confidence in rows:
        line = convert(text.strip())
        line = re.sub("([攻暴])(?:擎|撃)", r"\1擊", line).replace(
            "每秒攻次數", "每秒攻擊次數"
        )
        if line == "微兆權杖":
            line = "徵兆權杖"
            warnings.append("OCR 將「微兆權杖」辨識為徵兆權杖，請核對內建技能。")
        line = line.replace("處於你存在圍中的友方", "處於你存在範圍中的友方")
        if confidence < 0.82 and re.search(r"\d", line):
            warnings.append(f"OCR 信心偏低，請核對「{line}」。")
        # Require at least two distinguishing glyphs. Never turn Cat into Owl.
        if re.search(r"被(頭鷹|貓頭)之魂附身", line):
            warnings.append(f"辨識為貓頭鷹，原文「{line}」，請核對。")
            line = re.sub(r"被(頭鷹|貓頭)之魂附身", "被貓頭鷹之魂附身", line)
        lines.append(line)
    if any("PoE Overlay" in line for line in lines[:3]):
        for i, line in enumerate(lines):
            if line == "狂者之弓":
                line = "狂戰者之弓"
                warnings.append("OCR 可能漏字，請確認底材為狂戰者之弓。")
            lines[i] = line.replace("弓攻有", "弓攻擊擁有").replace(
                "%已裝備箭袋獲得的加成", "%從已裝備箭袋獲得的加成"
            )
    # Some fonts drop the last glyph on both the base and its class label.
    if any(s in ("雙手", "雙手錘") for s in lines[:6]):
        for i, line in enumerate(lines[:4]):
            if line in {"巨型巨", "鐵木巨"}:
                lines[i] += "錘"
                warnings.append(f"底材可能缺字，請核對「{lines[i]}」。")
    return "\n".join(lines), warnings


def key(text):
    return re.sub(r"\s+", "", text).casefold()


def dictionary(name):
    root = engine_dir() / "Data/poe2"
    for lang in ("zh-rTW", "zh-rCN"):
        path = root / lang / (name + ".json")
        if not path.is_file():
            raise ValueError("請先執行 python -m poe2 setup 安裝資料表。")
        yield from json.loads(path.read_text(encoding="utf-8"))["entries"].items()


@dataclass(frozen=True)
class BaseProfile:
    category: str
    subtype: str
    implicit: str
    socket_limit: int
    defence: int


@lru_cache(maxsize=1)
def base_profiles():
    """Read the intrinsic properties which a numeric affix search can't preserve."""
    profiles = {}
    for path in (engine_dir() / "PoE2/Data/Bases").glob("*.lua"):
        for block in path.read_text(encoding="utf-8").split("itemBases[")[1:]:
            fields = dict(
                re.findall(
                    r'^\s*(name|type|subType|implicit) = "([^"]+)"', block, re.MULTILINE
                )
            )
            name, kind = fields.get("name"), fields.get("type")
            if fields.get("subType") == "Warstaff":
                kind = "Warstaff"
            # PoB groups bucklers under Shield. Trade2 has a separate category.
            if kind == "Shield" and name and name.endswith(" Buckler"):
                kind = "Buckler"
            if name and kind in CATEGORIES:
                limit = re.search(r"socketLimit = (\d+)", block)
                defence = sum(
                    int(n)
                    for n in re.findall(
                        r"\b(?:Armour|Evasion|EnergyShield|Ward) = (\d+)", block
                    )
                )
                profiles[name] = BaseProfile(
                    CATEGORIES[kind],
                    fields.get("subType", ""),
                    fields.get("implicit", ""),
                    int(limit[1]) if limit else 0,
                    defence,
                )
    # The pinned pack lacks this evasion helmet. Unknown caps and defence
    # values stay zero so they cannot trigger a premium by themselves.
    profiles.setdefault("Plumed Cap", BaseProfile("armour.helmet", "Evasion", "", 0, 0))
    profiles.setdefault("Chronal Sceptre", BaseProfile("weapon.sceptre", "", "", 0, 0))
    profiles.setdefault(
        "Intricate Crossbow", BaseProfile("weapon.crossbow", "", "", 0, 0)
    )
    # New dagger bases absent from this PoB2 release. Use panel values only.
    for base in (
        "Storm Dagger",
        "Crescent Dagger",
        "Spectral Kris",
        "Honed Dagger",
        "Charged Dirk",
        "Midnight Dirk",
        "Ornate Knife",
        "Ritual Dagger",
        "Plate Piercer",
    ):
        profiles.setdefault(base, BaseProfile("weapon.dagger", "", "", 0, 0))
    return profiles


@lru_cache(maxsize=1)
def catalogue():
    categories = {name: profile.category for name, profile in base_profiles().items()}
    bases = {key(name): name for name in categories}
    uniques = {}
    for en, zh in dictionary("uniques"):
        uniques[key(en)] = uniques[key(zh)] = en
    for en, zh in dictionary("items"):
        if en in categories:
            bases[key(zh)] = en
    bases.setdefault("羽毛便帽", "Plumed Cap")
    bases.setdefault("風暴匕首", "Storm Dagger")
    bases.setdefault("砥鋒匕首", "Honed Dagger")
    bases.setdefault("錯綜十字弓", "Intricate Crossbow")
    bases.setdefault("時序權杖", "Chronal Sceptre")
    return bases, uniques, categories


RARITY = {
    "稀有": "rare",
    "傳奇": "unique",
    "传奇": "unique",
    "魔法": "magic",
    "普通": "normal",
}


def identity(lines):
    bases, uniques, categories = catalogue()
    rarity = title = base = ""
    positions = [i for i, line in enumerate(lines) if key(line) in bases]
    if len({key(lines[i]) for i in positions}) > 1:
        raise ValueError("圖片或文字內有多件裝備，請只保留目標物品。")
    for i, line in enumerate(lines[:12]):
        header = re.match(r"^(?:Rarity|稀有度)\s*:\s*(.+)$", line, re.IGNORECASE)
        if header:
            rarity = RARITY.get(header[1], header[1].lower())
            continue
        if key(line) in bases:
            base = bases[key(line)]
            previous = lines[i - 1] if i else ""
            if rarity == "unique":
                title = uniques.get(key(previous), previous)
            elif not rarity and key(previous) in uniques:
                title = uniques[key(previous)]
                rarity = "unique"
            break
    if not base:
        raise ValueError("無法確認底材，請提供完整物品名稱、底材及詞綴，或核對 OCR。")
    if rarity == "unique" and (not title or not title.isascii() or ":" in title):
        raise ValueError("無法確認傳奇名稱，請提供正確的英文名稱及底材。")
    if rarity and rarity not in {"rare", "unique"}:
        raise ValueError("目前支援已鑑定稀有及傳奇裝備。")
    return base, categories[base], title, rarity


def normalise(text):
    if not text.strip() or len(text) > 65536:
        raise ValueError("請提供一件物品的提示文字。")
    text = unicodedata.normalize("NFKC", text).replace("−", "-")
    lines = [
        s.strip() for s in text.splitlines() if s.strip() and not s.startswith("----")
    ]
    # Overlay's single physical and elemental values are already damage per
    # second. Only translate scalar rows on this panel, never tooltip ranges.
    if any("PoE Overlay" in s for s in lines[:3]) and any(
        s.startswith("每秒造成傷害:") for s in lines
    ):
        labels = {
            "每秒造成傷害": "DPS",
            "物理傷害": "Physical DPS",
            "元素傷害": "Elemental DPS",
            "暴率": "Critical Hit Chance",
        }
        headers = []
        body = []
        for line in lines:
            name, _, value = line.partition(":")
            if name in labels and re.fullmatch(r"\s*\d+(?:\.\d+)?%?", value):
                body.append(labels[name] + ":" + value)
            elif line.startswith("物品稀有度:"):
                headers.append("Rarity:" + value)
            else:
                body.append(line)
        lines = headers + body
    if (
        sum(bool(re.match(r"^(?:Rarity|稀有度)\s*:", x, re.IGNORECASE)) for x in lines)
        > 1
    ):
        raise ValueError("每次只可估一件物品。")
    if any(key(x) in {"unidentified", "未鑑定", "未鉴定"} for x in lines):
        raise ValueError("無法依未鑑定物品的詞綴估價。")
    return lines
