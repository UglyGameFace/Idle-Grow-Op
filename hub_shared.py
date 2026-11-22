from __future__ import annotations

from typing import Any


HUB_PAGES = (
    ("home", "Home", "🏠"),
    ("grow", "Grow", "🌱"),
    ("inventory", "Inventory", "🎒"),
    ("market", "Market", "🔨"),
    ("lab", "Lab", "⚗️"),
    ("crime", "Crime", "🕶️"),
    ("progress", "Progress", "📈"),
    ("social", "Social", "👥"),
    ("casino", "Casino", "🎰"),
    ("settings", "Settings", "⚙️"),
)

CASINO_GAMES = (
    ("slots", "Slots", "🎰"),
    ("coinflip", "Coinflip", "🪙"),
    ("blackjack", "Blackjack", "🃏"),
    ("roulette", "Roulette", "🎡"),
    ("dice", "Dice", "🎲"),
    ("hilo", "HiLo", "📈"),
    ("rps", "Rock Paper Scissors", "✊"),
    ("cups", "Cups", "🥤"),
    ("crash", "Crash", "🚀"),
    ("wheel", "Wheel", "🎯"),
    ("keno", "Keno", "🔢"),
)

HUB_SINGLE_FLIGHT_ACTIONS = frozenset(
    {
        "next_move",
        "plant",
        "harvest",
        "sell_all",
        "collect",
        "heist_stealth",
        "heist_loud",
        "heist_con",
        "steal_selected",
        "daily",
        "crew_leave",
        "crew_war",
        "prestige",
    }
)

SAFE_HUB_COMMANDS = frozenset(
    {
        "harvest",
        "status",
        "plant",
        "inventory",
        "sell",
        "process",
        "collect",
        "lab",
        "auction",
        "auction list",
        "bid",
        "heist",
        "steal",
        "launder",
        "heat",
        "heiststats",
        "topheists",
        "growdaily",
        "season",
        "sellconc",
        "automation",
        "strains",
        "setup",
        "sesh",
        "movie",
        "karaoke",
        "chat",
        "prestige",
        "growquests",
        "growachievements",
        "growlevel",
        "profile",
        "crew",
        "crew create",
        "crew join",
        "crew leave",
        "crew info",
        "crew deposit",
        "crew withdraw",
        "crew war",
        "district",
        "leaderboard",
    "market",
        "casino",
        "casinolb",
        "coinflip",
        "slots",
        "dice",
        "hilo",
        "rps",
        "cups",
        "keno",
        "crash",
        "wheel",
        "blackjack",
        "roulette",
        "world-mode",
        "profile-settings",
        "help",
    }
)


def _positive_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _sum_mapping(value: Any) -> int:
    if not isinstance(value, dict):
        return 0
    return sum(_positive_int(item) for item in value.values())


def _cash(value: Any) -> str:
    return "$" + f"{_positive_int(value):,}"


def _keno_bet_token(value: str) -> str:
    """Prevent small numeric Keno wagers from being parsed as number picks."""
    raw = str(value or "").strip()
    numeric = raw.replace(",", "").lstrip("$")
    return f"${numeric}" if numeric.isdigit() else raw
