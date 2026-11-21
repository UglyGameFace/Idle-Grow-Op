"""Profile signature link logic: platform URL rules, privacy, and summaries."""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import quote, urlparse, urlunparse

import discord

from plant_lifecycle import plant_is_ready
from profile_signature_contracts import DEFAULT_VISIBLE_FIELDS, FIELD_LABELS, GLOBAL_PRIVACY_KEY, GUILD_PRIVACY_KEY, IDENTITY_KEY
from progression_core import xp_needed_for_level


logger = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]{2,64}$")
_STEAM_ID_RE = re.compile(r"^\d{15,20}$")
_ROBLOX_ID_RE = re.compile(r"^\d{1,20}$")
_YOUTUBE_HANDLE_RE = re.compile(r"^@?[A-Za-z0-9_.-]{3,100}$")


def _configured_platform_emoji(platform_key: str, fallback: str) -> str:
    value = os.getenv(f"PROFILE_PLATFORM_EMOJI_{platform_key.upper()}", "").strip()
    if not value:
        return fallback
    if re.fullmatch(r"<a?:[A-Za-z0-9_]{2,32}:\d{15,22}>", value):
        return value
    logger.warning(
        "Ignoring invalid configured profile emoji for platform %s",
        platform_key,
    )
    return fallback


@dataclass(frozen=True)
class PlatformSpec:
    key: str
    label: str
    emoji: str
    hosts: frozenset[str]
    path_validator: Callable[[str], bool] | None = None
    username_url: Callable[[str], str | None] | None = None


def _single_path_segment(path: str) -> bool:
    parts = [part for part in path.split("/") if part]
    return len(parts) == 1 and bool(_SLUG_RE.fullmatch(parts[0]))


def _steam_path(path: str) -> bool:
    parts = [part for part in path.split("/") if part]
    if len(parts) != 2:
        return False
    prefix, identifier = parts
    if prefix == "profiles":
        return bool(_STEAM_ID_RE.fullmatch(identifier))
    if prefix == "id":
        return bool(_SLUG_RE.fullmatch(identifier))
    return False


def _youtube_path(path: str) -> bool:
    parts = [part for part in path.split("/") if part]
    if len(parts) == 1 and parts[0].startswith("@"):
        return bool(_YOUTUBE_HANDLE_RE.fullmatch(parts[0]))
    if len(parts) == 2 and parts[0] in {"channel", "c"}:
        return bool(_SLUG_RE.fullmatch(parts[1]))
    return False


def _roblox_path(path: str) -> bool:
    parts = [part for part in path.split("/") if part]
    return (
        len(parts) == 3
        and parts[0] == "users"
        and bool(_ROBLOX_ID_RE.fullmatch(parts[1]))
        and parts[2] == "profile"
    )


def _steam_url(username: str) -> str | None:
    value = username.strip()
    if _STEAM_ID_RE.fullmatch(value):
        return f"https://steamcommunity.com/profiles/{value}"
    if _SLUG_RE.fullmatch(value):
        return f"https://steamcommunity.com/id/{quote(value, safe='_.-')}"
    return None


def _twitch_url(username: str) -> str | None:
    value = username.strip().lstrip("@")
    if _SLUG_RE.fullmatch(value):
        return f"https://www.twitch.tv/{quote(value, safe='_.-')}"
    return None


def _kick_url(username: str) -> str | None:
    value = username.strip().lstrip("@")
    if _SLUG_RE.fullmatch(value):
        return f"https://kick.com/{quote(value, safe='_.-')}"
    return None


def _youtube_url(username: str) -> str | None:
    value = username.strip()
    if not value.startswith("@"):
        value = f"@{value}"
    if _YOUTUBE_HANDLE_RE.fullmatch(value):
        return f"https://www.youtube.com/{quote(value, safe='@_.-')}"
    return None


def _roblox_url(username: str) -> str | None:
    value = username.strip()
    if _ROBLOX_ID_RE.fullmatch(value):
        return f"https://www.roblox.com/users/{value}/profile"
    return None


PLATFORMS: dict[str, PlatformSpec] = {
    "steam": PlatformSpec(
        "steam",
        "Steam",
        _configured_platform_emoji("steam", "🎮"),
        frozenset({"steamcommunity.com", "www.steamcommunity.com"}),
        _steam_path,
        _steam_url,
    ),
    "epic": PlatformSpec("epic", "Epic Games", _configured_platform_emoji("epic", "🟦"), frozenset()),
    "xbox": PlatformSpec("xbox", "Xbox", _configured_platform_emoji("xbox", "🟢"), frozenset()),
    "playstation": PlatformSpec("playstation", "PlayStation", _configured_platform_emoji("playstation", "🔵"), frozenset()),
    "nintendo": PlatformSpec("nintendo", "Nintendo", _configured_platform_emoji("nintendo", "🔴"), frozenset()),
    "riot": PlatformSpec("riot", "Riot", _configured_platform_emoji("riot", "⚔️"), frozenset()),
    "battlenet": PlatformSpec("battlenet", "Battle.net", _configured_platform_emoji("battlenet", "🌀"), frozenset()),
    "roblox": PlatformSpec(
        "roblox",
        "Roblox",
        _configured_platform_emoji("roblox", "🟥"),
        frozenset({"roblox.com", "www.roblox.com"}),
        _roblox_path,
        _roblox_url,
    ),
    "twitch": PlatformSpec(
        "twitch",
        "Twitch",
        _configured_platform_emoji("twitch", "🟣"),
        frozenset({"twitch.tv", "www.twitch.tv"}),
        _single_path_segment,
        _twitch_url,
    ),
    "youtube": PlatformSpec(
        "youtube",
        "YouTube",
        _configured_platform_emoji("youtube", "▶️"),
        frozenset({"youtube.com", "www.youtube.com"}),
        _youtube_path,
        _youtube_url,
    ),
    "kick": PlatformSpec(
        "kick",
        "Kick",
        _configured_platform_emoji("kick", "🟩"),
        frozenset({"kick.com", "www.kick.com"}),
        _single_path_segment,
        _kick_url,
    ),
    "custom": PlatformSpec("custom", "Other Platform", _configured_platform_emoji("custom", "🔗"), frozenset()),
}


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_display(value: Any, *, limit: int = 100) -> str:
    text = discord.utils.escape_mentions(str(value))
    text = discord.utils.escape_markdown(text)
    return text[:limit]


def normalize_platform_url(platform_key: str, raw_url: str) -> str:
    spec = PLATFORMS.get(platform_key)
    if spec is None:
        raise ValueError("Unsupported platform.")
    value = raw_url.strip()
    if not value:
        return ""
    if not spec.hosts or spec.path_validator is None:
        raise ValueError(f"{spec.label} does not have a reliable public profile-link format.")
    parsed = urlparse(value)
    host = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Use a direct HTTPS {spec.label} profile URL.") from exc
    if (
        parsed.scheme.lower() != "https"
        or host not in spec.hosts
        or parsed.username
        or parsed.password
        or port not in (None, 443)
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(f"Use a direct HTTPS {spec.label} profile URL.")
    path = re.sub(r"/+", "/", parsed.path or "/")
    if not spec.path_validator(path):
        raise ValueError(f"That is not a recognized {spec.label} profile URL.")
    canonical_host = sorted(spec.hosts, key=lambda item: (item.startswith("www."), item))[0]
    return urlunparse(("https", canonical_host, path.rstrip("/"), "", "", ""))


def normalize_platform_entry(
    platform_key: str,
    username: str,
    raw_url: str = "",
    *,
    shared: bool = False,
    custom_label: str = "",
) -> dict[str, Any]:
    spec = PLATFORMS.get(platform_key)
    if spec is None:
        raise ValueError("Unsupported platform.")
    clean_username = " ".join(username.strip().split())
    if not clean_username:
        raise ValueError("Enter a username, handle, or account ID.")
    if len(clean_username) > 80:
        raise ValueError("The username is too long.")

    label = spec.label
    if platform_key == "custom":
        label = " ".join(custom_label.strip().split())
        if not label:
            raise ValueError("Enter the platform name.")
        if len(label) > 30:
            raise ValueError("The platform name is too long.")
        if raw_url.strip():
            raise ValueError("Custom platforms are username-only for safety.")

    safe_url = ""
    if raw_url.strip():
        safe_url = normalize_platform_url(platform_key, raw_url)
    elif spec.username_url is not None:
        safe_url = spec.username_url(clean_username) or ""

    return {
        "platform": platform_key,
        "label": label,
        "username": clean_username,
        "url": safe_url,
        "shared": bool(shared),
    }


def _global_privacy(account: dict[str, Any]) -> tuple[bool, set[str]]:
    raw = account.get(GLOBAL_PRIVACY_KEY)
    if not isinstance(raw, dict):
        return True, set(DEFAULT_VISIBLE_FIELDS)
    enabled = bool(raw.get("signature_enabled", True))
    visible = {
        str(value)
        for value in raw.get("visible_fields", DEFAULT_VISIBLE_FIELDS)
        if str(value) in FIELD_LABELS
    }
    return enabled, visible


def _guild_privacy(profile: dict[str, Any]) -> tuple[bool, set[str]]:
    raw = profile.get(GUILD_PRIVACY_KEY)
    if not isinstance(raw, dict):
        return False, set()
    disabled = bool(raw.get("signature_disabled", False))
    hidden = {
        str(value)
        for value in raw.get("hidden_fields", [])
        if str(value) in FIELD_LABELS
    }
    return disabled, hidden


def effective_visible_fields(
    account: dict[str, Any],
    profile: dict[str, Any],
    *,
    server_allowed: set[str] | None = None,
) -> set[str]:
    enabled, global_visible = _global_privacy(account)
    server_disabled, server_hidden = _guild_privacy(profile)
    if not enabled or server_disabled:
        return set()
    visible = global_visible - server_hidden
    if server_allowed is not None:
        visible &= server_allowed
    return visible


def shared_platform_entries(account: dict[str, Any]) -> list[dict[str, Any]]:
    identity = account.get(IDENTITY_KEY)
    if not isinstance(identity, dict):
        return []
    raw_platforms = identity.get("platforms")
    if not isinstance(raw_platforms, dict):
        return []

    entries: list[dict[str, Any]] = []
    for key, raw in raw_platforms.items():
        if not isinstance(raw, dict) or not raw.get("shared", False):
            continue
        platform_key = str(raw.get("platform") or key)
        spec = PLATFORMS.get(platform_key)
        label = str(raw.get("label") or (spec.label if spec else platform_key.title()))
        username = str(raw.get("username") or "").strip()
        if not username:
            continue
        url = ""
        raw_url = str(raw.get("url") or "").strip()
        if raw_url and platform_key in PLATFORMS:
            try:
                url = normalize_platform_url(platform_key, raw_url)
            except ValueError:
                url = ""
        entries.append(
            {
                "key": str(key),
                "platform": platform_key,
                "label": label[:30],
                "username": username[:80],
                "url": url,
                "emoji": spec.emoji if spec else "🔗",
            }
        )
    entries.sort(key=lambda item: (item["label"].lower(), item["username"].lower()))
    return entries


def _crew_name(profile: dict[str, Any], world: dict[str, Any]) -> str | None:
    crew_id = profile.get("crew_id")
    if not crew_id:
        return None
    crews = world.get("crews")
    if not isinstance(crews, dict):
        return None
    crew = crews.get(str(crew_id))
    if not isinstance(crew, dict):
        return None
    name = str(crew.get("name") or "").strip()
    return name or None


def _grow_summary(profile: dict[str, Any], world: dict[str, Any]) -> str:
    plants = profile.get("plants")
    if not isinstance(plants, list) or not plants:
        return "No active plants"
    now = time.time()
    ready = sum(
        1
        for plant in plants
        if isinstance(plant, dict)
        and plant_is_ready(profile, world, plant, now=now)
    )
    growing = max(0, len(plants) - ready)
    pieces = []
    if ready:
        pieces.append(f"✅ {ready} ready")
    if growing:
        pieces.append(f"🌿 {growing} growing")
    return " • ".join(pieces) or "No active plants"


def _inventory_summary(profile: dict[str, Any]) -> str:
    items = profile.get("items")
    flower = profile.get("flower_stash")
    concentrates = profile.get("concentrates")
    item_count = (
        sum(max(0, _safe_int(value)) for value in items.values())
        if isinstance(items, dict)
        else 0
    )
    flower_count = (
        sum(max(0, _safe_int(value)) for value in flower.values())
        if isinstance(flower, dict)
        else 0
    )
    concentrate_count = (
        sum(max(0, _safe_int(value)) for value in concentrates.values())
        if isinstance(concentrates, dict)
        else 0
    )
    return (
        f"{item_count} items • "
        f"{flower_count:,}g flower • {concentrate_count:,}g concentrates"
    )


def _xp_line(profile: dict[str, Any]) -> str:
    level = max(1, _safe_int(profile.get("level"), 1))
    xp = max(0, _safe_int(profile.get("xp")))
    needed = max(1, _safe_int(xp_needed_for_level(level), 1))
    percent = min(100, int((xp / needed) * 100))
    filled = min(10, max(0, percent // 10))
    bar = "🟦" * filled + "⬜" * (10 - filled)
    return f"**Level {level}** • {xp:,}/{needed:,} XP\n{bar} {percent}%"
