"""Profile signatures cog; link logic lives in signature_links, views in signature_views."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from typing import Any

import discord
from discord.ext import commands
from panel_actions import panel_action

from persistence_context import GuildContextRequired, require_guild_id
from profile_signature_contracts import (
    ALL_PROFILE_FIELDS,
    DEFAULT_SERVER_ALLOWED_FIELDS,
    DEFAULT_VISIBLE_FIELDS,
    FIELD_LABELS,
    GLOBAL_PRIVACY_KEY,
    GUILD_PRIVACY_KEY,
    IDENTITY_KEY,
    SIGNATURE_ALLOWED_FIELDS_KEY,
    SIGNATURE_CHANNELS_KEY,
    SIGNATURE_CONFIG_KEY,
    SIGNATURE_ENABLED_KEY,
    SIGNATURE_STATE_KEY,
)
from progression_core import xp_needed_for_level
from world_modes import MODE_LABELS, resolve_game_scope

logger = logging.getLogger(__name__)

SIGNATURE_MARKER = "Idle Grow Live Signature"
SIGNATURE_DEBOUNCE_SECONDS = 2.5
SIGNATURE_CHANNEL_COOLDOWN_SECONDS = 8.0
SIGNATURE_USER_COOLDOWN_SECONDS = 20.0
SIGNATURE_SAME_SPEAKER_REFRESH_SECONDS = 90.0
SIGNATURE_HISTORY_SCAN_LIMIT = 100

from signature_links import (
    PLATFORMS,
    _crew_name,
    _global_privacy,
    _grow_summary,
    _guild_privacy,
    _inventory_summary,
    _safe_display,
    _safe_int,
    _xp_line,
    effective_visible_fields,
    shared_platform_entries,
)
from signature_links import (
    _configured_platform_emoji,
    normalize_platform_entry,
    normalize_platform_url,
)
from signature_views import (
    PlatformLinkView,
    ProfileOwnerView,
    ProfileSettingsView,
    _OpenProfileSettingsButton,
)

__all__ = [
    "PLATFORMS",
    "ProfileOwnerView",
    "ProfileSettingsView",
    "ProfileSignatures",
    "_OpenProfileSettingsButton",
    "_configured_platform_emoji",
    "_crew_name",
    "_global_privacy",
    "_grow_summary",
    "_guild_privacy",
    "_inventory_summary",
    "_safe_display",
    "_safe_int",
    "_xp_line",
    "effective_visible_fields",
    "normalize_platform_entry",
    "normalize_platform_url",
    "shared_platform_entries",
]


class ProfileSignatures(commands.Cog):
    """User-controlled profile cards and non-repetitive live signatures."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._pending: dict[tuple[int, int], asyncio.Task] = {}
        self._cleanup_tasks: set[asyncio.Task] = set()
        self._channel_generation: dict[tuple[int, int], int] = {}
        self._channel_locks: dict[tuple[int, int], asyncio.Lock] = {}
        self._channel_last_update: dict[tuple[int, int], float] = {}
        self._user_last_update: dict[tuple[int, int], float] = {}
        self._rank_cache: dict[int, tuple[float, dict[int, int]]] = {}
        self._reconciled_guild_ids: set[int] = set()

    def cog_unload(self) -> None:
        for task in [*self._pending.values(), *self._cleanup_tasks]:
            if not task.done():
                task.cancel()
        self._pending.clear()
        self._cleanup_tasks.clear()
        self._channel_generation.clear()
        self._reconciled_guild_ids.clear()

    def _lock_for(self, guild_id: int, channel_id: int) -> asyncio.Lock:
        key = (int(guild_id), int(channel_id))
        lock = self._channel_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._channel_locks[key] = lock
        return lock

    def _bump_channel_generation(self, key: tuple[int, int]) -> int:
        generation = self._channel_generation.get(key, 0) + 1
        self._channel_generation[key] = generation
        pending = self._pending.pop(key, None)
        if pending is not None and not pending.done():
            pending.cancel()
        return generation

    async def _discover_owned_signatures(
        self,
        channel: discord.TextChannel,
    ) -> list[discord.Message] | None:
        cards: list[discord.Message] = []
        try:
            async for message in channel.history(limit=SIGNATURE_HISTORY_SCAN_LIMIT):
                if self.bot.user is None or message.author.id != self.bot.user.id:
                    continue
                if not message.embeds:
                    continue
                if (message.embeds[0].footer.text or "") == SIGNATURE_MARKER:
                    cards.append(message)
        except discord.DiscordException:
            return None
        cards.sort(key=lambda message: message.id, reverse=True)
        return cards

    def _schedule_user_card_cleanup(
        self,
        user_id: int,
        *,
        guild_id: int | None = None,
    ) -> None:
        async def runner() -> None:
            if guild_id is not None:
                await self.remove_user_cards(int(guild_id), int(user_id))
                return
            for guild in list(self.bot.guilds):
                await self.remove_user_cards(guild.id, int(user_id))

        task = asyncio.create_task(
            runner(),
            name=f"profile-signature-privacy-cleanup-{user_id}",
        )
        self._cleanup_tasks.add(task)

        def report_failure(done: asyncio.Task) -> None:
            self._cleanup_tasks.discard(done)
            if done.cancelled():
                return
            try:
                done.result()
            except Exception:
                logger.exception(
                    "Could not clean live profile cards after a privacy change for user %s",
                    user_id,
                )

        task.add_done_callback(report_failure)

    async def _get_signature_config(self, guild_id: int) -> dict[str, Any]:
        world = await self.bot.db.get_world(int(guild_id))
        raw = world.get(SIGNATURE_CONFIG_KEY)
        return dict(raw) if isinstance(raw, dict) else {}

    async def save_platform(
        self,
        user_id: int,
        key: str,
        entry: dict[str, Any],
    ) -> None:
        async with self.bot.db.account_lock(int(user_id)):
            account = await self.bot.db.get_account(int(user_id))
            identity = account.setdefault(IDENTITY_KEY, {})
            platforms = identity.setdefault("platforms", {})
            platforms[str(key)] = dict(entry)
            if entry.get("shared", False):
                privacy = account.setdefault(GLOBAL_PRIVACY_KEY, {})
                visible = {
                    str(value)
                    for value in privacy.get("visible_fields", DEFAULT_VISIBLE_FIELDS)
                    if str(value) in FIELD_LABELS
                }
                visible.add("platforms")
                privacy["visible_fields"] = sorted(visible)
            self.bot.db.mark_account_dirty(int(user_id))
        self._schedule_user_card_cleanup(int(user_id))

    async def remove_platform(self, user_id: int, key: str) -> None:
        async with self.bot.db.account_lock(int(user_id)):
            account = await self.bot.db.get_account(int(user_id))
            identity = account.get(IDENTITY_KEY)
            if isinstance(identity, dict):
                platforms = identity.get("platforms")
                if isinstance(platforms, dict):
                    platforms.pop(str(key), None)
                    self.bot.db.mark_account_dirty(int(user_id))
        self._schedule_user_card_cleanup(int(user_id))

    async def update_global_privacy(
        self,
        user_id: int,
        *,
        signature_enabled: bool | None = None,
        visible_fields: set[str] | None = None,
    ) -> None:
        async with self.bot.db.account_lock(int(user_id)):
            account = await self.bot.db.get_account(int(user_id))
            privacy = account.setdefault(GLOBAL_PRIVACY_KEY, {})
            if signature_enabled is not None:
                privacy["signature_enabled"] = bool(signature_enabled)
            if visible_fields is not None:
                privacy["visible_fields"] = sorted(
                    value for value in visible_fields if value in FIELD_LABELS
                )
            self.bot.db.mark_account_dirty(int(user_id))
        self._schedule_user_card_cleanup(int(user_id))

    async def update_server_privacy(
        self,
        guild_id: int,
        user_id: int,
        *,
        signature_disabled: bool | None = None,
        hidden_fields: set[str] | None = None,
    ) -> None:
        async with self.bot.db.scope_lock(int(guild_id)):
            profile = await self.bot.db.get_profile(int(guild_id), int(user_id))
            privacy = profile.setdefault(GUILD_PRIVACY_KEY, {})
            if signature_disabled is not None:
                privacy["signature_disabled"] = bool(signature_disabled)
            if hidden_fields is not None:
                privacy["hidden_fields"] = sorted(
                    value for value in hidden_fields if value in FIELD_LABELS
                )
            self.bot.db.mark_profile_dirty(int(guild_id), int(user_id))
        self._schedule_user_card_cleanup(int(user_id), guild_id=int(guild_id))

    async def build_settings_panel(
        self,
        guild_id: int,
        user_id: int,
    ) -> tuple[discord.Embed, ProfileSettingsView]:
        account = await self.bot.db.get_account(int(user_id))
        profile = await self.bot.db.get_profile(int(guild_id), int(user_id))
        global_enabled, global_visible = _global_privacy(account)
        server_disabled, server_hidden = _guild_privacy(profile)

        identity = account.get(IDENTITY_KEY)
        platforms = identity.get("platforms") if isinstance(identity, dict) else {}
        lines = []
        if isinstance(platforms, dict):
            for key, entry in sorted(platforms.items()):
                if not isinstance(entry, dict):
                    continue
                platform_key = str(entry.get("platform") or key)
                spec = PLATFORMS.get(platform_key)
                label = str(entry.get("label") or (spec.label if spec else key.title()))
                emoji = spec.emoji if spec else "🔗"
                username = str(entry.get("username") or "").strip()
                if not username:
                    continue
                state = "🌐 Shared" if entry.get("shared", False) else "🔒 Private"
                link_state = " • linked" if entry.get("url") else " • username only"
                safe_label = _safe_display(label, limit=30)
                safe_username = _safe_display(username, limit=80)
                lines.append(
                    f"{emoji} **{safe_label}:** `{safe_username}` — {state}{link_state}"
                )

        embed = discord.Embed(
            title="🪪 Profile & Signature Settings",
            description=(
                "Your platform accounts are global, while this server may hide additional fields. "
                "Platform accounts stay private until you explicitly mark them as shared."
            ),
            color=discord.Color.green(),
        )
        embed.add_field(
            name="Signature status",
            value=(
                f"Everywhere: **{'Enabled' if global_enabled else 'Disabled'}**\n"
                f"This server: **{'Disabled' if server_disabled else 'Allowed'}**"
            ),
            inline=False,
        )
        embed.add_field(
            name="Visible by default",
            value=(
                ", ".join(FIELD_LABELS[key] for key in ALL_PROFILE_FIELDS if key in global_visible)
                or "Nothing"
            ),
            inline=False,
        )
        embed.add_field(
            name="Hidden in this server",
            value=(
                ", ".join(FIELD_LABELS[key] for key in ALL_PROFILE_FIELDS if key in server_hidden)
                or "Nothing extra"
            ),
            inline=False,
        )
        embed.add_field(
            name="Saved platforms",
            value="\n".join(lines[:20]) or "No gaming or social accounts saved yet.",
            inline=False,
        )
        embed.set_footer(
            text="Select a platform to add/edit it. Use the visibility menus for privacy."
        )
        return embed, ProfileSettingsView(self, user_id, guild_id, account, profile)

    async def _rank_for(self, guild_id: int, user_id: int) -> int | None:
        now = time.monotonic()
        cached = self._rank_cache.get(int(guild_id))
        if cached is None or now - cached[0] > 60:
            try:
                rows = await self.bot.db.list_guild_leaderboard(int(guild_id), limit=100)
            except Exception:
                return None
            ranks = {
                int(row_user_id): index
                for index, (row_user_id, _amount) in enumerate(rows, start=1)
            }
            cached = (now, ranks)
            self._rank_cache[int(guild_id)] = cached
        return cached[1].get(int(user_id))

    async def _profile_components(
        self,
        guild: discord.Guild,
        member: discord.Member,
        *,
        server_allowed: set[str] | None = None,
    ) -> tuple[
        dict[str, Any],
        dict[str, Any],
        dict[str, Any],
        set[str],
        list[dict[str, Any]],
        Any,
    ]:
        account = await self.bot.db.get_account(member.id)
        privacy_profile = await self.bot.db.get_profile(guild.id, member.id)
        game_scope = await resolve_game_scope(self.bot.db, guild.id, member.id)
        profile = await self.bot.db.get_profile(game_scope.scope_id, member.id)
        world = await self.bot.db.get_world(game_scope.scope_id)
        visible = effective_visible_fields(
            account,
            privacy_profile,
            server_allowed=server_allowed,
        )
        visible = set(visible)
        if game_scope.solo:
            visible.discard("crew")
            visible.discard("rank")
        platforms = shared_platform_entries(account) if "platforms" in visible else []
        return account, profile, world, visible, platforms, game_scope

    async def build_full_profile(
        self,
        guild: discord.Guild,
        member: discord.Member,
        *,
        viewer_id: int,
    ) -> tuple[discord.Embed, discord.ui.View | None]:
        _account, profile, world, visible, platforms, game_scope = await self._profile_components(
            guild,
            member,
        )
        embed = discord.Embed(
            title=f"👤 {member.display_name}",
            color=member.color,
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(
            name="🌍 Active Save",
            value=f"{game_scope.emoji} **{MODE_LABELS[game_scope.mode]}**",
            inline=False,
        )

        if "level" in visible:
            embed.add_field(name="⭐ Level & XP", value=_xp_line(profile), inline=False)
        if "crew" in visible:
            embed.add_field(
                name="🧢 Crew",
                value=_crew_name(profile, world) or "No crew",
                inline=True,
            )
        if "grow_status" in visible:
            embed.add_field(
                name="🌱 Grow",
                value=_grow_summary(profile, world),
                inline=True,
            )
        if "wealth" in visible:
            embed.add_field(
                name="💰 Wealth",
                value=(
                    f"Clean: **${max(0, _safe_int(profile.get('grams'))):,}**\n"
                    f"Dirty: **${max(0, _safe_int(profile.get('dirty_cash'))):,}**"
                ),
                inline=True,
            )
        if "inventory" in visible:
            embed.add_field(
                name="🎒 Inventory",
                value=_inventory_summary(profile),
                inline=False,
            )
        if "rank" in visible and game_scope.multiplayer:
            rank = await self._rank_for(game_scope.scope_id, member.id)
            if rank is not None:
                rank_label = "Open World Rank" if game_scope.cross_server else "Server Rank"
                embed.add_field(name=f"🏆 {rank_label}", value=f"#{rank}", inline=True)
        if "achievements" in visible:
            achievements = profile.get("achievements")
            count = len(achievements) if isinstance(achievements, list) else 0
            embed.add_field(name="🏅 Achievements", value=str(count), inline=True)
        if "activity" in visible:
            embed.add_field(
                name="📈 Activity",
                value=(
                    f"Daily streak: **{max(0, _safe_int(profile.get('daily_streak')))}**\n"
                    f"Prestige: **{max(0, _safe_int(profile.get('prestige')))}**"
                ),
                inline=True,
            )
        if platforms:
            embed.add_field(
                name="🎮 Platforms",
                value="\n".join(
                    f"{entry['emoji']} **{_safe_display(entry['label'], limit=30)}:** "
                    f"`{_safe_display(entry['username'], limit=80)}`"
                    for entry in platforms
                )[:1024],
                inline=False,
            )
        if not embed.fields:
            embed.description = "This player keeps their profile details private."

        view: discord.ui.View | None = None
        if viewer_id == member.id:
            view = ProfileOwnerView(self, member.id, guild.id, platforms)
        elif any(entry.get("url") for entry in platforms):
            view = PlatformLinkView(platforms, timeout=None)
        if view is not None and view.truncated:
            # Audit C2: never drop platform links silently.
            embed.set_footer(text=view.truncation_notice)
        return embed, view

    async def _build_signature(
        self,
        guild: discord.Guild,
        member: discord.Member,
        config: dict[str, Any],
    ) -> tuple[discord.Embed, discord.ui.View | None, str] | None:
        raw_allowed = config.get(SIGNATURE_ALLOWED_FIELDS_KEY, DEFAULT_SERVER_ALLOWED_FIELDS)
        server_allowed = {
            str(value)
            for value in raw_allowed
            if str(value) in FIELD_LABELS
        }
        _account, profile, world, visible, platforms, game_scope = await self._profile_components(
            guild,
            member,
            server_allowed=server_allowed,
        )
        if not visible:
            return None

        lines: list[str] = [
            f"{game_scope.emoji} **{MODE_LABELS[game_scope.mode]}**"
        ]
        if "level" in visible:
            level = max(1, _safe_int(profile.get("level"), 1))
            xp = max(0, _safe_int(profile.get("xp")))
            needed = max(1, _safe_int(xp_needed_for_level(level), 1))
            lines.append(f"⭐ **Level {level}** • {xp:,}/{needed:,} XP")
        if "crew" in visible:
            crew = _crew_name(profile, world)
            if crew:
                lines.append(f"🧢 **Crew:** {_safe_display(crew, limit=80)}")
        if "grow_status" in visible:
            lines.append(f"🌱 **Grow:** {_grow_summary(profile, world)}")
        if "wealth" in visible:
            total = max(0, _safe_int(profile.get("grams"))) + max(
                0, _safe_int(profile.get("dirty_cash"))
            )
            lines.append(f"💰 **Net worth:** ${total:,}")
        if "inventory" in visible:
            lines.append(f"🎒 **Inventory:** {_inventory_summary(profile)}")
        if "rank" in visible and game_scope.multiplayer:
            rank = await self._rank_for(game_scope.scope_id, member.id)
            if rank is not None:
                rank_label = "Open World rank" if game_scope.cross_server else "Server rank"
                lines.append(f"🏆 **{rank_label}:** #{rank}")
        if "achievements" in visible:
            achievements = profile.get("achievements")
            count = len(achievements) if isinstance(achievements, list) else 0
            lines.append(f"🏅 **Achievements:** {count}")
        if "activity" in visible:
            lines.append(
                f"📈 **Daily streak:** {max(0, _safe_int(profile.get('daily_streak')))}"
            )
        if platforms:
            lines.append(
                " • ".join(
                    f"{entry['emoji']} **{_safe_display(entry['label'], limit=30)}:** "
                    f"`{_safe_display(entry['username'], limit=80)}`"
                    for entry in platforms[:6]
                )
            )
        if not lines:
            return None

        embed = discord.Embed(
            description="\n".join(lines)[:4000],
            color=member.color,
        )
        embed.set_author(
            name=member.display_name,
            icon_url=member.display_avatar.url,
        )
        embed.set_footer(text=SIGNATURE_MARKER)

        fingerprint_payload = {
            "user_id": member.id,
            "name": member.display_name,
            "avatar": str(member.display_avatar.url),
            "description": embed.description,
            "platforms": platforms,
        }
        fingerprint = hashlib.sha256(
            json.dumps(fingerprint_payload, sort_keys=True).encode("utf-8")
        ).hexdigest()[:20]
        view = (
            PlatformLinkView(platforms, timeout=None)
            if any(entry.get("url") for entry in platforms)
            else None
        )
        if view is not None and view.truncated:
            # Audit C2: the footer carries the signature marker, so the
            # truncation note rides in the description instead.
            embed.description = (
                f"{embed.description}\n{view.truncation_notice}"
            )[:4000]
        return embed, view, fingerprint

    @panel_action("profile-settings", cog="ProfileSignatures", guild_only=True)
    async def profile_settings(self, ctx: commands.Context) -> None:
        try:
            guild_id = require_guild_id(ctx)
        except GuildContextRequired as exc:
            await ctx.send(f"❌ {exc}.")
            return
        interaction = getattr(ctx, "interaction", None)
        if interaction is None:
            await ctx.send(
                "🔒 Profile settings are private. Use `/profile-settings` in the server."
            )
            return

        defer = getattr(ctx, "defer", None)
        owns_application_response = callable(defer)
        if owns_application_response and not interaction.response.is_done():
            await defer(ephemeral=True)

        embed, view = await self.build_settings_panel(guild_id, ctx.author.id)
        if owns_application_response:
            view.message = await interaction.edit_original_response(embed=embed, view=view)
            return
        view.message = await ctx.send(embed=embed, view=view, ephemeral=True)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if (
            message.guild is None
            or not isinstance(message.author, discord.Member)
            or message.author.bot
            or message.webhook_id is not None
            or not isinstance(message.channel, discord.TextChannel)
            or message.type not in {discord.MessageType.default, discord.MessageType.reply}
        ):
            return

        config = await self._get_signature_config(message.guild.id)
        if not config.get(SIGNATURE_ENABLED_KEY, False):
            return
        configured_ids = {
            _safe_int(value)
            for value in config.get(SIGNATURE_CHANNELS_KEY, [])
            if _safe_int(value) > 0
        }
        if message.channel.id not in configured_ids:
            return

        context = await self.bot.get_context(message)
        if context.valid:
            return

        key = (message.guild.id, message.channel.id)
        generation = self._bump_channel_generation(key)
        task = asyncio.create_task(
            self._debounced_refresh(message, generation),
            name=f"profile-signature-{message.guild.id}-{message.channel.id}",
        )
        self._pending[key] = task

        def _remove(done: asyncio.Task) -> None:
            if self._pending.get(key) is done:
                self._pending.pop(key, None)

        task.add_done_callback(_remove)

    async def _debounced_refresh(
        self,
        message: discord.Message,
        generation: int,
    ) -> None:
        key = (message.guild.id, message.channel.id)
        task = asyncio.current_task()
        try:
            await asyncio.sleep(SIGNATURE_DEBOUNCE_SECONDS)
            if self._channel_generation.get(key) != generation:
                return
            if self._pending.get(key) is task:
                self._pending.pop(key, None)
            await self._refresh_signature(message, generation)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception(
                "Live profile signature failed guild=%s channel=%s",
                getattr(message.guild, "id", None),
                getattr(message.channel, "id", None),
            )
            reporter = getattr(self.bot, "report_command_error", None)
            if callable(reporter) and message.guild is not None:
                await reporter(
                    guild_id=message.guild.id,
                    title="Live profile signature failure",
                    description=(
                        f"channel={message.channel.id} "
                        f"error={type(exc).__name__}. No user profile data was included."
                    ),
                )

    async def _fetch_owned_signature(
        self,
        channel: discord.TextChannel,
        message_id: int,
    ) -> discord.Message | None:
        try:
            message = await channel.fetch_message(int(message_id))
        except (discord.NotFound, discord.Forbidden, discord.HTTPException, TypeError, ValueError):
            return None
        if self.bot.user is None or message.author.id != self.bot.user.id:
            return None
        if not message.embeds:
            return None
        footer = message.embeds[0].footer.text or ""
        return message if footer == SIGNATURE_MARKER else None

    async def _clear_state(self, guild_id: int, channel_id: int) -> None:
        async with self.bot.db.scope_lock(int(guild_id)):
            world = await self.bot.db.get_world(int(guild_id))
            raw_state = world.get(SIGNATURE_STATE_KEY)
            if isinstance(raw_state, dict) and str(channel_id) in raw_state:
                raw_state.pop(str(channel_id), None)
                self.bot.db.mark_world_dirty(int(guild_id))

    async def _store_state(
        self,
        guild_id: int,
        channel_id: int,
        *,
        message_id: int,
        user_id: int,
        fingerprint: str,
        updated_at: float,
    ) -> None:
        async with self.bot.db.scope_lock(int(guild_id)):
            world = await self.bot.db.get_world(int(guild_id))
            state = world.setdefault(SIGNATURE_STATE_KEY, {})
            state[str(channel_id)] = {
                "message_id": int(message_id),
                "user_id": int(user_id),
                "fingerprint": str(fingerprint),
                "updated_at": float(updated_at),
            }
            self.bot.db.mark_world_dirty(int(guild_id))

    async def _refresh_signature(
        self,
        trigger: discord.Message,
        generation: int,
    ) -> None:
        guild = trigger.guild
        channel = trigger.channel
        member = trigger.author
        if (
            guild is None
            or not isinstance(channel, discord.TextChannel)
            or not isinstance(member, discord.Member)
        ):
            return

        key = (guild.id, channel.id)
        async with self._lock_for(*key):
            if self._channel_generation.get(key) != generation:
                return
            config = await self._get_signature_config(guild.id)
            if not config.get(SIGNATURE_ENABLED_KEY, False):
                return
            configured_ids = {
                _safe_int(value)
                for value in config.get(SIGNATURE_CHANNELS_KEY, [])
                if _safe_int(value) > 0
            }
            if channel.id not in configured_ids or guild.me is None:
                return
            permissions = channel.permissions_for(guild.me)
            if not (
                permissions.view_channel
                and permissions.send_messages
                and permissions.embed_links
                and permissions.read_message_history
            ):
                return

            built = await self._build_signature(guild, member, config)
            if built is None:
                return
            embed, view, fingerprint = built

            world = await self.bot.db.get_world(guild.id)
            raw_state = world.get(SIGNATURE_STATE_KEY)
            state = (
                dict(raw_state.get(str(channel.id), {}))
                if isinstance(raw_state, dict)
                and isinstance(raw_state.get(str(channel.id)), dict)
                else {}
            )
            monotonic_now = time.monotonic()
            epoch_now = time.time()
            prior_user_id = _safe_int(state.get("user_id"))
            prior_fingerprint = str(state.get("fingerprint") or "")
            prior_updated = float(state.get("updated_at", 0) or 0)

            old_message = None
            old_message_id = _safe_int(state.get("message_id"))
            if old_message_id > 0:
                old_message = await self._fetch_owned_signature(channel, old_message_id)
            if old_message is None:
                discovered = await self._discover_owned_signatures(channel)
                if discovered is None:
                    return
                old_message = discovered[0] if discovered else None
                for duplicate in discovered[1:]:
                    try:
                        await duplicate.delete()
                    except discord.DiscordException:
                        pass

            if (
                old_message is not None
                and channel.last_message_id == old_message.id
                and prior_user_id == member.id
                and prior_fingerprint == fingerprint
            ):
                return

            if (
                old_message is not None
                and prior_user_id == member.id
                and prior_fingerprint == fingerprint
                and epoch_now - prior_updated < SIGNATURE_SAME_SPEAKER_REFRESH_SECONDS
            ):
                return

            channel_wait = SIGNATURE_CHANNEL_COOLDOWN_SECONDS - (
                monotonic_now - self._channel_last_update.get(key, 0)
            )
            user_key = (guild.id, member.id)
            user_wait = SIGNATURE_USER_COOLDOWN_SECONDS - (
                monotonic_now - self._user_last_update.get(user_key, 0)
            )
            delay = max(0.0, channel_wait, user_wait)
            if delay:
                await asyncio.sleep(delay)
            if self._channel_generation.get(key) != generation:
                return

            latest_config = await self._get_signature_config(guild.id)
            if not latest_config.get(SIGNATURE_ENABLED_KEY, False):
                return
            latest_channel_ids = {
                _safe_int(value)
                for value in latest_config.get(SIGNATURE_CHANNELS_KEY, [])
                if _safe_int(value) > 0
            }
            if channel.id not in latest_channel_ids or guild.me is None:
                return
            latest_permissions = channel.permissions_for(guild.me)
            if not (
                latest_permissions.view_channel
                and latest_permissions.send_messages
                and latest_permissions.embed_links
                and latest_permissions.read_message_history
            ):
                return
            rebuilt = await self._build_signature(guild, member, latest_config)
            if rebuilt is None:
                return
            embed, view, fingerprint = rebuilt
            if self._channel_generation.get(key) != generation:
                return

            if old_message is not None:
                try:
                    await old_message.delete()
                except discord.NotFound:
                    pass
                except (discord.Forbidden, discord.HTTPException):
                    return

            try:
                sent = await channel.send(
                    embed=embed,
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.DiscordException:
                await self._clear_state(guild.id, channel.id)
                return
            if view is not None:
                view.message = sent

            recorded_monotonic = time.monotonic()
            recorded_epoch = time.time()
            self._channel_last_update[key] = recorded_monotonic
            self._user_last_update[user_key] = recorded_monotonic
            try:
                await self._store_state(
                    guild.id,
                    channel.id,
                    message_id=sent.id,
                    user_id=member.id,
                    fingerprint=fingerprint,
                    updated_at=recorded_epoch,
                )
            except Exception:
                try:
                    await sent.delete()
                except discord.DiscordException:
                    pass
                try:
                    await self._clear_state(guild.id, channel.id)
                except Exception:
                    logger.exception(
                        "Could not clear failed signature state guild=%s channel=%s",
                        guild.id,
                        channel.id,
                    )
                raise

    async def remove_user_cards(self, guild_id: int, user_id: int) -> None:
        guild = self.bot.get_guild(int(guild_id))
        if guild is None:
            return
        config = await self._get_signature_config(guild.id)
        world = await self.bot.db.get_world(guild.id)
        raw_state = world.get(SIGNATURE_STATE_KEY)
        state = dict(raw_state) if isinstance(raw_state, dict) else {}
        channel_ids = {
            _safe_int(value)
            for value in config.get(SIGNATURE_CHANNELS_KEY, [])
            if _safe_int(value) > 0
        }
        channel_ids.update(
            _safe_int(value) for value in state if _safe_int(value) > 0
        )

        for channel_id in channel_ids:
            key = (guild.id, channel_id)
            self._bump_channel_generation(key)
            async with self._lock_for(*key):
                current_world = await self.bot.db.get_world(guild.id)
                current_state = current_world.get(SIGNATURE_STATE_KEY)
                descriptor = (
                    current_state.get(str(channel_id), {})
                    if isinstance(current_state, dict)
                    else {}
                )
                if not isinstance(descriptor, dict):
                    continue
                if _safe_int(descriptor.get("user_id")) != int(user_id):
                    continue
                channel = guild.get_channel(channel_id)
                if isinstance(channel, discord.TextChannel):
                    message = await self._fetch_owned_signature(
                        channel,
                        _safe_int(descriptor.get("message_id")),
                    )
                    if message is not None:
                        try:
                            await message.delete()
                        except discord.DiscordException:
                            pass
                await self._clear_state(guild.id, channel_id)

    async def sync_guild_configuration(self, guild: discord.Guild) -> None:
        config = await self._get_signature_config(guild.id)
        enabled = bool(config.get(SIGNATURE_ENABLED_KEY, False))
        configured_ids = {
            _safe_int(value)
            for value in config.get(SIGNATURE_CHANNELS_KEY, [])
            if _safe_int(value) > 0
        }
        world = await self.bot.db.get_world(guild.id)
        raw_state = world.get(SIGNATURE_STATE_KEY)
        state = dict(raw_state) if isinstance(raw_state, dict) else {}
        remove_ids = {
            _safe_int(channel_id)
            for channel_id in state
            if _safe_int(channel_id) > 0
            and (not enabled or _safe_int(channel_id) not in configured_ids)
        }
        active_keys = set(self._channel_generation) | set(self._pending)
        remove_ids.update(
            channel_id
            for active_guild_id, channel_id in active_keys
            if active_guild_id == guild.id
            and (not enabled or channel_id not in configured_ids)
        )
        for channel_id in remove_ids:
            key = (guild.id, channel_id)
            self._bump_channel_generation(key)
            async with self._lock_for(*key):
                current_world = await self.bot.db.get_world(guild.id)
                current_state = current_world.get(SIGNATURE_STATE_KEY)
                descriptor = (
                    current_state.get(str(channel_id), {})
                    if isinstance(current_state, dict)
                    else {}
                )
                channel = guild.get_channel(channel_id)
                if isinstance(channel, discord.TextChannel) and isinstance(descriptor, dict):
                    message = await self._fetch_owned_signature(
                        channel,
                        _safe_int(descriptor.get("message_id")),
                    )
                    if message is not None:
                        try:
                            await message.delete()
                        except discord.DiscordException:
                            pass
                await self._clear_state(guild.id, channel_id)
        if enabled:
            await self.reconcile_guild(guild)

    async def invalidate_guild_cards(self, guild: discord.Guild) -> None:
        await self.disable_guild(guild)

    async def disable_guild(self, guild: discord.Guild) -> None:
        config = await self._get_signature_config(guild.id)
        world = await self.bot.db.get_world(guild.id)
        raw_state = world.get(SIGNATURE_STATE_KEY)
        state = dict(raw_state) if isinstance(raw_state, dict) else {}
        keys = {key for key in self._channel_generation if key[0] == guild.id}
        keys.update(key for key in self._pending if key[0] == guild.id)
        keys.update(
            (guild.id, _safe_int(value))
            for value in config.get(SIGNATURE_CHANNELS_KEY, [])
            if _safe_int(value) > 0
        )
        keys.update(
            (guild.id, _safe_int(value))
            for value in state
            if _safe_int(value) > 0
        )
        for key in keys:
            self._bump_channel_generation(key)

        for key in sorted(keys):
            _guild_id, channel_id = key
            async with self._lock_for(*key):
                current_world = await self.bot.db.get_world(guild.id)
                current_state = current_world.get(SIGNATURE_STATE_KEY)
                descriptor = (
                    current_state.get(str(channel_id), {})
                    if isinstance(current_state, dict)
                    else {}
                )
                channel = guild.get_channel(channel_id)
                if isinstance(channel, discord.TextChannel) and isinstance(descriptor, dict):
                    message = await self._fetch_owned_signature(
                        channel,
                        _safe_int(descriptor.get("message_id")),
                    )
                    if message is not None:
                        try:
                            await message.delete()
                        except discord.DiscordException:
                            pass
                await self._clear_state(guild.id, channel_id)

        async with self.bot.db.scope_lock(guild.id):
            mutable_world = await self.bot.db.get_world(guild.id)
            if SIGNATURE_STATE_KEY in mutable_world:
                mutable_world.pop(SIGNATURE_STATE_KEY, None)
                self.bot.db.mark_world_dirty(guild.id)

    async def reconcile_guild(self, guild: discord.Guild) -> None:
        config = await self._get_signature_config(guild.id)
        if not config.get(SIGNATURE_ENABLED_KEY, False):
            return
        configured_ids = {
            _safe_int(value)
            for value in config.get(SIGNATURE_CHANNELS_KEY, [])
            if _safe_int(value) > 0
        }
        for channel_id in configured_ids:
            channel = guild.get_channel(channel_id)
            if not isinstance(channel, discord.TextChannel) or guild.me is None:
                continue
            permissions = channel.permissions_for(guild.me)
            if not (
                permissions.view_channel
                and permissions.read_message_history
                and permissions.send_messages
                and permissions.embed_links
            ):
                continue
            cards = await self._discover_owned_signatures(channel)
            if cards is None:
                continue
            keep = cards[0] if cards else None
            for duplicate in cards[1:]:
                try:
                    await duplicate.delete()
                except discord.DiscordException:
                    pass

            if keep is None:
                await self._clear_state(guild.id, channel.id)
                continue

            world = await self.bot.db.get_world(guild.id)
            raw_state = world.get(SIGNATURE_STATE_KEY)
            current = (
                raw_state.get(str(channel.id), {})
                if isinstance(raw_state, dict)
                else {}
            )
            await self._store_state(
                guild.id,
                channel.id,
                message_id=keep.id,
                user_id=_safe_int(current.get("user_id")),
                fingerprint=str(current.get("fingerprint") or ""),
                updated_at=float(current.get("updated_at", 0) or 0),
            )

    async def _reconcile_guild_if_needed(self, guild: discord.Guild) -> bool:
        guild_id = int(guild.id)
        if guild_id in self._reconciled_guild_ids:
            return True
        try:
            await self.reconcile_guild(guild)
        except Exception:
            logger.exception(
                "Could not reconcile profile signatures for guild %s; will retry later",
                guild_id,
            )
            return False
        self._reconciled_guild_ids.add(guild_id)
        return True

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        for guild in list(self.bot.guilds):
            await self._reconcile_guild_if_needed(guild)

    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild) -> None:
        self._reconciled_guild_ids.discard(int(guild.id))
        await self._reconcile_guild_if_needed(guild)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ProfileSignatures(bot))
