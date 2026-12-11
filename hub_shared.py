from __future__ import annotations

import re
from typing import Any


# Persistent hub panel routing (audit finding B1).
#
# Every hub component carries a stable custom_id that encodes the panel's
# guild and owner plus the component kind (and the action for buttons):
#
#     gh1:<guild_id>:<owner_id>:<kind>
#     gh1:<guild_id>:<owner_id>:act:<action>
#
# The live GameHubView dispatches presses on panels it still tracks. After
# a bot restart no view is tracked, and the DynamicItem classes registered
# at startup (hub_components) match these ids by template, rehydrate a
# fresh view for exactly that guild+owner, and run the same handlers.
# Worst case length is ~68 characters, inside Discord's 100-char limit.
HUB_CUSTOM_ID_PREFIX = "gh1"

_HUB_ID_PARTS = r"(?P<guild>\d+):(?P<owner>\d+)"


def hub_custom_id(guild_id: int, owner_id: int, kind: str, action: str | None = None) -> str:
    base = f"{HUB_CUSTOM_ID_PREFIX}:{int(guild_id)}:{int(owner_id)}"
    if kind == "act":
        return f"{base}:act:{action}"
    return f"{base}:{kind}"


def hub_custom_id_template(kind: str) -> str:
    """Regex template for one component kind, for DynamicItem registration."""
    if kind == "act":
        return rf"{HUB_CUSTOM_ID_PREFIX}:{_HUB_ID_PARTS}:act:(?P<action>[a-z0-9_-]+)"
    return rf"{HUB_CUSTOM_ID_PREFIX}:{_HUB_ID_PARTS}:{kind}"


_HUB_CUSTOM_ID_RE = re.compile(
    rf"{HUB_CUSTOM_ID_PREFIX}:(?P<guild>\d+):(?P<owner>\d+):"
    rf"(?P<kind>page|seed|qty|conc|steal|casino|act)"
    rf"(?::(?P<action>[a-z0-9_-]+))?"
)


def parse_hub_custom_id(custom_id: str | None) -> tuple[int, int, str, str | None] | None:
    """Parse a hub custom_id into (guild_id, owner_id, kind, action)."""
    if not custom_id:
        return None
    match = _HUB_CUSTOM_ID_RE.fullmatch(custom_id)
    if match is None:
        return None
    kind = match["kind"]
    action = match["action"]
    if kind == "act" and not action:
        return None
    if kind != "act" and action is not None:
        return None
    return int(match["guild"]), int(match["owner"]), kind, action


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
        "sellconc_all",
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

# Registry command names whose handlers move money or scarce state.
# _run_panel_action holds the hub's per-(guild, owner) action lock for
# these commands no matter how they were reached — button dispatch
# already holds the lock for its single-flight actions, but modal
# submits (bid, auction list, launder, crew bank, casino bets) call
# run_command directly and bypassed the lock entirely (finding D3).
HUB_LOCKED_PANEL_COMMANDS = frozenset(
    {
        "plant",
        "harvest",
        "sell",
        "sellconc",
        "collect",
        "process",
        "heist",
        "steal",
        "growdaily",
        "prestige",
        "crew leave",
        "crew war",
        "bid",
        "auction list",
        "launder",
        "crew deposit",
        "crew withdraw",
    }
    | {key for key, _label, _emoji in CASINO_GAMES}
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
