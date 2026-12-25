"""Default Reave level-role ladder; first five roles are intentionally numbered."""

from dataclasses import dataclass


@dataclass(frozen=True)
class LevelRole:
    level: int
    name: str
    color: int


_NAMES = (
    "1", "2", "3", "4", "5",
    "🔥 Ember Scout", "🌫️ Ash Walker", "🕯️ Lantern Keeper", "🧭 Trailblazer", "🌲 Grove Warden",
    "🪨 Stonebound", "🗡️ Blade Initiate", "🛡️ Shieldbearer", "🏹 Path Ranger", "🐺 Night Stalker",
    "🌙 Moon Seeker", "⭐ Starwatcher", "🌌 Rift Runner", "🔮 Rune Reader", "🧿 Relic Keeper",
    "⚒️ Forge Adept", "🧪 Ember Alchemist", "📜 Lorekeeper", "🪶 Featherbound", "🦅 Sky Sentinel",
    "🌊 Tide Strider", "❄️ Frostbound", "🌪️ Stormcaller", "⚡ Thunderborn", "🔥 Flame Warden",
    "🐉 Dragonkin", "🦊 Wildheart", "🐺 Pack Leader", "🪄 Spellweaver", "🧙 Arcane Sage",
    "🗝️ Gatekeeper", "🏰 Keep Defender", "👑 Crown Guard", "⚔️ Battleborn", "🛡️ Vanguard",
    "🌠 Astral Knight", "🌑 Eclipse Rider", "☀️ Dawnbringer", "🕊️ Spirit Guide", "🧬 Mythic Soul",
    "🐦 Phoenix Ascendant", "🪐 Celestial Herald", "🧿 Ancient One", "🌟 Eternal Champion", "🏆 Reave Legend",
)


def tier_color(level):
    if level <= 5:
        return 0x95A5A6
    if level <= 15:
        return 0xE67E22
    if level <= 25:
        return 0x2ECC71
    if level <= 35:
        return 0x9B59B6
    if level <= 45:
        return 0x3498DB
    return 0xF1C40F


LEVEL_ROLES = tuple(LevelRole(index, name, tier_color(index)) for index, name in enumerate(_NAMES, 1))
ROLE_PAGES = (len(LEVEL_ROLES) + 9) // 10


def role_page(page):
    if not isinstance(page, int) or isinstance(page, bool) or not 1 <= page <= ROLE_PAGES:
        raise ValueError(f"Page must be 1–{ROLE_PAGES}.")
    start = (page - 1) * 10
    return LEVEL_ROLES[start:start + 10]
