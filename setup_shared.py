"""Shared setup-wizard data: channel purposes and permission health."""

from __future__ import annotations

from dataclasses import dataclass

import discord

from guild_config import ANNOUNCEMENT_CHANNEL_KEY, GAME_CHANNEL_KEY

REQUIRED_CHANNEL_PERMISSIONS = (
    "view_channel",
    "send_messages",
    "embed_links",
    "read_message_history",
)


@dataclass(frozen=True)
class ChannelPurpose:
    key: str
    label: str
    emoji: str
    create_name: str
    description: str
    test_title: str
    test_description: str


GAME_CHANNEL = ChannelPurpose(
    key=GAME_CHANNEL_KEY,
    label="Main Game Channel",
    emoji="🌿",
    create_name="idle-grow",
    description=(
        "The recommended home for Idle Grow commands and community play. "
        "Commands remain usable elsewhere so nobody gets locked out."
    ),
    test_title="🌿 Idle Grow Game Hub Ready",
    test_description="This channel is configured as this server's main Idle Grow play hub.",
)
ANNOUNCEMENT_CHANNEL = ChannelPurpose(
    key=ANNOUNCEMENT_CHANNEL_KEY,
    label="Announcement Channel",
    emoji="📢",
    create_name="idle-grow-news",
    description=(
        "Receives special world-event and major market notices. If disabled, "
        "the configured game channel is used as a safe fallback."
    ),
    test_title="📢 Idle Grow Announcement Test",
    test_description="World events and major market notices can be delivered here.",
)


def _can_manage_guild(member: discord.Member) -> bool:
    return bool(member.guild_permissions.manage_guild or member.guild.owner_id == member.id)


def _permission_health(
    channel: discord.abc.GuildChannel,
    member: discord.Member,
) -> tuple[bool, list[str]]:
    permissions = channel.permissions_for(member)
    missing = [
        name.replace("_", " ").title()
        for name in REQUIRED_CHANNEL_PERMISSIONS
        if not getattr(permissions, name, False)
    ]
    return not missing, missing
