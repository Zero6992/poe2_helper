# SPDX-License-Identifier: GPL-3.0-only
"""Identify bases worth a second market check. No fixed premiums."""

import json
from collections import Counter, defaultdict
from functools import lru_cache

from ...runtime import ASSETS
from .input import base_profiles


@lru_cache(maxsize=1)
def base_guide():
    """Versioned market observations, without listings, accounts or prices."""
    path = ASSETS / "market_bases.json"
    return json.loads(path.read_text(encoding="utf-8"))


def saved_base(item, league):
    """Only select a search strategy. Price bands always use current rare asks."""
    if item.name:
        return None
    guide = base_guide()
    if league.strip().casefold() != guide["league"].casefold():
        return None
    group = guide["categories"].get(item.category)
    if not group or item.base not in group["bases"]:
        return None
    if item.category == "weapon.sceptre" and item.values.get("level:Minion") not in (
        3,
        4,
    ):
        return None
    if item.category == "armour.helmet" and "level:Minion" not in item.values:
        return None
    if item.category == "armour.gloves" and "attackSpeed" not in item.values:
        return None
    if item.category in ("weapon.wand", "weapon.staff") and not spell_levels(item):
        return None
    return {
        "asOf": guide["asOf"],
        "league": guide["league"],
        "criterion": group["criterion"],
        **group["bases"][item.base],
    }


def spell_levels(item):
    return {k for k in item.values if k.startswith("level:") and k.endswith("Spell")}


# A reason triggers another search, not a valuation. Local data may predate
# a changed implicit (notably the Double Limb Bow).
SPECIAL_IMPLICITS = {
    "maximum quality": "品質上限",
    "additional arrow": "額外箭矢",
    "additional projectile": "額外投射物",
    "additional skill slot": "額外技能欄",
    "maximum resistances": "最大抗性",
    "increased maximum life": "百分比生命",
    "increased maximum mana": "百分比魔力",
    "gains bonuses from socketed items": "特殊插槽加成",
    "modifiers allowed": "特殊前後綴數量",
    "+1 prefix modifier allowed": "額外前綴",
    "+1 suffix modifier allowed": "額外後綴",
    "has 3 sockets": "額外插槽",
    "has 4 sockets": "額外插槽",
}

# These intrinsic rolls can share a label with an explicit modifier. In a
# copied tooltip, the implicit appears first and often has no "(implicit)" tag.
BASE_ROLLS = {
    "Visceral Quiver": ("attackCrit", 20, 30, "固定攻擊暴率"),
    "Primed Quiver": ("attackSpeed", 7, 10, "固定攻擊速度"),
    "Solar Amulet": ("spirit", 10, 15, "固定精魂"),
    "Biostatic Ring": ("maxEleRes", 1, 1, "最大抗性"),
    "Double Limb Bow": ("repeat", 20, 25, "額外重複攻擊"),
    "Gemini Bow": ("bowProjectileChance", 50, 50, "固定 50% 額外投射物機率"),
}


@lru_cache(maxsize=1)
def candidates():
    groups = defaultdict(list)
    for name, profile in base_profiles().items():
        groups[profile.category, profile.subtype].append((name, profile))
    reasons = {base: roll[-1] for base, roll in BASE_ROLLS.items()}
    for entries in groups.values():
        # Compare bare base defences within a single defence archetype only.
        peak = max(p.defence for _, p in entries)
        usual = Counter(p.socket_limit for _, p in entries).most_common(1)[0][0]
        for name, profile in entries:
            if peak and len(entries) >= 5 and profile.defence >= peak * 0.95:
                reasons[name] = "同類高基礎防禦"
            if usual and profile.socket_limit > usual:
                reasons[name] = "較高插槽上限"
            for token, why in SPECIAL_IMPLICITS.items():
                if token in profile.implicit.casefold():
                    reasons[name] = why
                    break
    return reasons


def reason(item):
    if item.name or item.category == "flask.charm":
        return None
    if "repeat" in item.values:
        return "額外重複攻擊"
    return candidates().get(item.base)


def compatible(target, other):
    """Exclude exceptional bases and unlike defences from the ordinary pool."""
    if target.base == other.base:
        return True
    if "Trarthan Cannon" in (target.base, other.base):
        # Its implicit prevents firing ammunition, unlike ordinary crossbows.
        return False
    if target.minion_sceptre and other.minion_sceptre:
        # Compare minion affixes across innate spells. Check the base separately.
        return True
    if reason(other):
        return False
    a = base_profiles().get(target.base)
    b = base_profiles().get(other.base)
    if not a or not b:
        return False
    if a.subtype != b.subtype:
        return False
    # The ranking stage checks the level of the shared spell affix.
    if (
        target.category == other.category
        and target.category in ("weapon.wand", "weapon.staff")
        and spell_levels(target) & spell_levels(other)
    ):
        return True
    # Innate spells can change what a caster base is used for.
    if "Grants Skill:" in a.implicit or "Grants Skill:" in b.implicit:
        return a.implicit == b.implicit
    return True
