"""Server setup wizard cog; views live in setup_views, shared data in setup_shared."""

from __future__ import annotations


from panel_actions import panel_action
from responder import GameResponder
import discord
from discord import app_commands
from discord.ext import commands

from ai import AI_CONFIG_KEY, AI_ENABLED_KEY
from guild_config import (
    ANNOUNCEMENT_CHANNEL_KEY,
    ERROR_LOG_CHANNEL_KEY,
    GAME_CHANNEL_KEY,
    WORLD_SETTINGS_KEY,
)
from notification_preferences import (
    ANNOUNCEMENT_ROLE_KEY,
    role_is_mentionable_by_bot,
)
from sesh import (
    ALLOW_ALL_VOICE_ROOMS_KEY as SESH_ALLOW_ALL_KEY,
    PING_ROLE_ID_KEY as SESH_PING_ROLE_KEY,
    PRIVATE_CATEGORY_ID_KEY as SESH_PRIVATE_CATEGORY_KEY,
    SESH_CONFIG_KEY,
    SESH_ENABLED_KEY,
    VOICE_CHANNELS_KEY as SESH_VOICE_CHANNELS_KEY,
)
from profile_signature_contracts import DEFAULT_SERVER_ALLOWED_FIELDS, FIELD_LABELS, SIGNATURE_ALLOWED_FIELDS_KEY, SIGNATURE_CHANNELS_KEY, SIGNATURE_CONFIG_KEY, SIGNATURE_ENABLED_KEY
from world_modes import world_mode_status

from setup_shared import (
    ANNOUNCEMENT_CHANNEL,
    GAME_CHANNEL,
    REQUIRED_CHANNEL_PERMISSIONS,
    ChannelPurpose,
    _can_manage_guild,
    _permission_health,
)
from setup_views import (
    AISetupView,
    AnnouncementRoleSelect,
    ChannelConfigView,
    ClearAnnouncementRoleButton,
    ConfiguredChannelSelect,
    ErrorLogChannelSelect,
    OwnedSetupView,
    SeshSetupView,
    SetupView,
    SignatureChannelSelect,
    SignatureFieldSelect,
    SignatureSetupView,
)

__all__ = [
    "AISetupView",
    "ANNOUNCEMENT_CHANNEL",
    "AnnouncementRoleSelect",
    "ChannelConfigView",
    "ChannelPurpose",
    "ClearAnnouncementRoleButton",
    "ConfiguredChannelSelect",
    "ErrorLogChannelSelect",
    "GAME_CHANNEL",
    "OwnedSetupView",
    "REQUIRED_CHANNEL_PERMISSIONS",
    "SeshSetupView",
    "Setup",
    "SetupView",
    "SignatureChannelSelect",
    "SignatureFieldSelect",
    "SignatureSetupView",
]


class Setup(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def set_channel_setting(
        self,
        guild_id: int,
        key: str,
        channel_id: int | None,
    ) -> None:
        async with self.bot.db.scope_lock(int(guild_id)):
            world = await self.bot.db.get_world(int(guild_id))
            settings = world.setdefault(WORLD_SETTINGS_KEY, {})
            if channel_id is None:
                settings.pop(key, None)
            else:
                settings[key] = int(channel_id)
            self.bot.db.mark_world_dirty(int(guild_id))

    async def get_channel_setting_id(self, guild_id: int, key: str) -> int | None:
        world = await self.bot.db.get_world(int(guild_id))
        channel_id = world.get(WORLD_SETTINGS_KEY, {}).get(key)
        return int(channel_id) if channel_id else None

    async def get_configured_channel(
        self,
        guild: discord.Guild,
        key: str,
    ) -> discord.TextChannel | None:
        channel_id = await self.get_channel_setting_id(guild.id, key)
        if channel_id is None:
            return None
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel) or guild.me is None:
            return None
        healthy, _missing = _permission_health(channel, guild.me)
        return channel if healthy else None

    async def channel_status(self, guild: discord.Guild, key: str) -> str:
        channel_id = await self.get_channel_setting_id(guild.id, key)
        channel = guild.get_channel(channel_id) if channel_id is not None else None
        if channel_id is None:
            return "🔴 **Not configured**"
        if not isinstance(channel, discord.TextChannel):
            return "🟠 **Needs attention** — saved channel was deleted or is unusable"
        if guild.me is None:
            return f"🟡 {channel.mention} — unable to verify permissions"
        healthy, missing = _permission_health(channel, guild.me)
        if healthy:
            return f"🟢 **Healthy** — {channel.mention}"
        return f"🟠 **Needs attention** — {channel.mention}\nMissing: {', '.join(missing)}"


    async def announcement_role_status(self, guild: discord.Guild) -> str:
        role_id = await self.get_channel_setting_id(guild.id, ANNOUNCEMENT_ROLE_KEY)
        if role_id is None:
            return "🔕 **Silent** — no ping role selected"
        role = guild.get_role(role_id)
        if not isinstance(role, discord.Role):
            return "🟠 **Needs attention** — saved role was deleted"
        if role.is_default():
            return "🟠 **Needs attention** — @everyone cannot be used"
        if role_is_mentionable_by_bot(guild, role):
            return f"🟢 **Healthy** — {role.mention}"
        return (
            f"🟠 **Needs attention** — {role.mention} cannot be mentioned by the bot"
        )

    async def update_sesh_config(self, guild_id: int, **changes: object) -> None:
        async with self.bot.db.scope_lock(int(guild_id)):
            world = await self.bot.db.get_world(int(guild_id))
            config = world.setdefault(SESH_CONFIG_KEY, {})
            for key, value in changes.items():
                if value is None:
                    config.pop(key, None)
                else:
                    config[key] = value
            self.bot.db.mark_world_dirty(int(guild_id))

    async def get_sesh_config(self, guild_id: int) -> dict:
        world = await self.bot.db.get_world(int(guild_id))
        return dict(world.get(SESH_CONFIG_KEY, {}))

    async def sesh_status(self, guild: discord.Guild) -> str:
        config = await self.get_sesh_config(guild.id)
        if not config.get(SESH_ENABLED_KEY, False):
            return "⚪ **Optional and disabled**"
        if config.get(SESH_ALLOW_ALL_KEY, False):
            room_status = "all voice rooms"
        else:
            valid_rooms = [
                guild.get_channel(int(channel_id))
                for channel_id in config.get(SESH_VOICE_CHANNELS_KEY, [])
                if str(channel_id).isdigit()
            ]
            valid_rooms = [
                channel
                for channel in valid_rooms
                if isinstance(channel, (discord.VoiceChannel, discord.StageChannel))
            ]
            if not valid_rooms:
                return "🟠 **Needs attention** — enabled without usable voice rooms"
            room_status = f"{len(valid_rooms)} selected voice room(s)"
        return f"🟢 **Enabled** — {room_status}"

    async def build_sesh_panel(self, guild: discord.Guild) -> discord.Embed:
        config = await self.get_sesh_config(guild.id)
        role_id = config.get(SESH_PING_ROLE_KEY)
        role = guild.get_role(int(role_id)) if role_id else None
        role_status = role.mention if role else "No ping role — starts silently"

        category_id = config.get(SESH_PRIVATE_CATEGORY_KEY)
        category = guild.get_channel(int(category_id)) if category_id else None
        if category_id and not isinstance(category, discord.CategoryChannel):
            category_status = "🟠 Saved category was deleted"
        elif isinstance(category, discord.CategoryChannel):
            category_status = f"{category.name} — temporary rooms auto-delete"
        else:
            category_status = "Disabled — no temporary private rooms"

        if config.get(SESH_ALLOW_ALL_KEY, False):
            voice_status = "All server voice rooms"
        else:
            channels = [
                guild.get_channel(int(channel_id))
                for channel_id in config.get(SESH_VOICE_CHANNELS_KEY, [])
                if str(channel_id).isdigit()
            ]
            channels = [
                channel
                for channel in channels
                if isinstance(channel, (discord.VoiceChannel, discord.StageChannel))
            ]
            voice_status = ", ".join(channel.mention for channel in channels[:10]) or "None selected"

        embed = discord.Embed(
            title="🔥 Optional Sesh Setup",
            description=(
                "Sesh is an optional Idle Grow community feature. Nothing is created or "
                "pinged unless a server manager deliberately configures it. Presence-based "
                "XP and Puff & Pass keep it connected to the game."
            ),
            color=discord.Color.green(),
        )
        embed.add_field(
            name="Status",
            value=await self.sesh_status(guild),
            inline=False,
        )
        embed.add_field(name="Allowed voice rooms", value=voice_status, inline=False)
        embed.add_field(name="Start ping", value=role_status, inline=False)
        embed.add_field(name="Private rooms", value=category_status, inline=False)
        embed.add_field(
            name="Automatic cleanup",
            value=(
                "Only temporary `idle-grow-temp-sesh-*` rooms are deleted. They are cleaned "
                "after ending, expiry, empty timeout, disable, failed activation, or restart. "
                "Permanent server channels, categories, roles, and permissions are never changed."
            ),
            inline=False,
        )
        embed.set_footer(
            text="Select rooms first, then enable. The ping role and private category are optional."
        )
        return embed


    async def update_ai_config(self, guild_id: int, **changes: object) -> None:
        async with self.bot.db.scope_lock(int(guild_id)):
            world = await self.bot.db.get_world(int(guild_id))
            config = world.setdefault(AI_CONFIG_KEY, {})
            for key, value in changes.items():
                if value is None:
                    config.pop(key, None)
                else:
                    config[key] = value
            self.bot.db.mark_world_dirty(int(guild_id))

    async def get_ai_config(self, guild_id: int) -> dict:
        world = await self.bot.db.get_world(int(guild_id))
        return dict(world.get(AI_CONFIG_KEY, {}))

    async def ai_status(self, guild: discord.Guild) -> str:
        config = await self.get_ai_config(guild.id)
        if not config.get(AI_ENABLED_KEY, False):
            return "⚪ **Optional and disabled**"
        ai_cog = self.bot.get_cog("AI")
        if ai_cog is None or not hasattr(ai_cog, "service_health"):
            return "🟠 **Needs attention** — AI extension is unavailable"
        healthy, detail = ai_cog.service_health()
        if healthy:
            return f"🟢 **Enabled and healthy** — {detail}"
        return f"🟠 **Needs attention** — {detail}"

    async def build_ai_panel(self, guild: discord.Guild) -> discord.Embed:
        ai_cog = self.bot.get_cog("AI")
        if ai_cog is None or not hasattr(ai_cog, "service_health"):
            service_status = "🔴 AI extension is not loaded"
        else:
            healthy, detail = ai_cog.service_health()
            service_status = ("🟢 " if healthy else "🟠 ") + detail

        embed = discord.Embed(
            title="🤖 Optional Idle Grow AI",
            description=(
                "AI game help is optional per server and disabled by default. The OpenRouter "
                "key and model configuration belong to the bot host; server owners never enter "
                "or see secrets. The assistant cannot grant items, currency, XP, or generate images."
            ),
            color=discord.Color.green(),
        )
        embed.add_field(
            name="Server status",
            value=await self.ai_status(guild),
            inline=False,
        )
        embed.add_field(name="Provider health", value=service_status, inline=False)
        embed.add_field(
            name="Private test",
            value=(
                "Test AI sends a tiny health prompt through the same request path as `/chat`. "
                "The result is visible only to the manager using this panel."
            ),
            inline=False,
        )
        embed.add_field(
            name="Privacy and errors",
            value=(
                "Provider failures can route to this server's configured error log, but prompts, "
                "responses, API keys, and provider secrets are never included."
            ),
            inline=False,
        )
        embed.set_footer(text="Test first, then enable. Run /setup anytime to disable it again.")
        return embed



    async def update_signature_config(
        self,
        guild_id: int,
        **changes: object,
    ) -> None:
        async with self.bot.db.scope_lock(int(guild_id)):
            world = await self.bot.db.get_world(int(guild_id))
            config = world.setdefault(SIGNATURE_CONFIG_KEY, {})
            for key, value in changes.items():
                if value is None:
                    config.pop(key, None)
                else:
                    config[key] = value
            self.bot.db.mark_world_dirty(int(guild_id))

    async def get_signature_config(self, guild_id: int) -> dict:
        world = await self.bot.db.get_world(int(guild_id))
        raw = world.get(SIGNATURE_CONFIG_KEY)
        return dict(raw) if isinstance(raw, dict) else {}

    async def signature_channels(
        self,
        guild: discord.Guild,
    ) -> list[discord.TextChannel]:
        config = await self.get_signature_config(guild.id)
        if guild.me is None:
            return []
        channels: list[discord.TextChannel] = []
        for raw_channel_id in config.get(SIGNATURE_CHANNELS_KEY, []):
            try:
                channel_id = int(raw_channel_id)
            except (TypeError, ValueError):
                continue
            channel = guild.get_channel(channel_id)
            if not isinstance(channel, discord.TextChannel):
                continue
            healthy, _missing = _permission_health(channel, guild.me)
            if healthy:
                channels.append(channel)
        return channels

    async def signature_status(self, guild: discord.Guild) -> str:
        config = await self.get_signature_config(guild.id)
        channel_ids = [
            value
            for value in config.get(SIGNATURE_CHANNELS_KEY, [])
            if str(value).isdigit()
        ]
        if not config.get(SIGNATURE_ENABLED_KEY, False):
            if channel_ids:
                return f"⚪ **Optional and disabled** — {len(channel_ids)} channel(s) selected"
            return "⚪ **Optional and disabled**"
        channels = await self.signature_channels(guild)
        if not channels:
            return "🟠 **Needs attention** — enabled without a usable channel"
        return f"🟢 **Enabled** — {len(channels)} channel(s), one card per channel"

    async def build_signature_panel(self, guild: discord.Guild) -> discord.Embed:
        config = await self.get_signature_config(guild.id)
        channels = await self.signature_channels(guild)
        configured_ids = {
            int(value)
            for value in config.get(SIGNATURE_CHANNELS_KEY, [])
            if str(value).isdigit()
        }
        missing_count = max(0, len(configured_ids) - len(channels))
        channel_text = (
            ", ".join(channel.mention for channel in channels[:15])
            or "None selected"
        )
        if missing_count:
            channel_text += f"\n🟠 {missing_count} saved channel(s) missing or unhealthy"

        raw_allowed = config.get(
            SIGNATURE_ALLOWED_FIELDS_KEY,
            DEFAULT_SERVER_ALLOWED_FIELDS,
        )
        allowed = [
            FIELD_LABELS[str(value)]
            for value in raw_allowed
            if str(value) in FIELD_LABELS
        ]
        embed = discord.Embed(
            title="🪪 Live Profile Signatures",
            description=(
                "Keeps one compact Idle Grow profile card for the latest eligible speaker "
                "in each selected channel. It does not alter, delete, or impersonate user messages."
            ),
            color=discord.Color.green(),
        )
        embed.add_field(
            name="Status",
            value=await self.signature_status(guild),
            inline=False,
        )
        embed.add_field(
            name="Channels",
            value=channel_text,
            inline=False,
        )
        embed.add_field(
            name="Fields this server permits",
            value=", ".join(allowed) or "None",
            inline=False,
        )
        embed.add_field(
            name="Anti-spam behavior",
            value=(
                "One active card per channel. Message bursts are debounced, repeated messages "
                "from the same person do not keep reposting the card, and channel/user cooldowns "
                "limit Discord API traffic."
            ),
            inline=False,
        )
        embed.add_field(
            name="User privacy always wins",
            value=(
                "Players can opt out or hide individual fields with `/profile-settings`. "
                "Platform accounts are private until the player explicitly shares them."
            ),
            inline=False,
        )
        embed.set_footer(
            text="Select channels and permitted fields, then enable. Disabled by default."
        )
        return embed


    async def build_channel_panel(
        self,
        guild: discord.Guild,
        purpose: ChannelPurpose,
    ) -> discord.Embed:
        embed = discord.Embed(
            title=f"{purpose.emoji} {purpose.label}",
            description=purpose.description,
            color=discord.Color.green(),
        )
        embed.add_field(
            name="Current status",
            value=await self.channel_status(guild, purpose.key),
            inline=False,
        )
        if purpose.key == ANNOUNCEMENT_CHANNEL_KEY:
            embed.add_field(
                name="Optional announcement ping",
                value=await self.announcement_role_status(guild),
                inline=False,
            )
            footer = (
                "Choose a channel and optional role. Test messages never ping the role."
            )
        else:
            footer = "Choose a channel, use this channel, create one, test, or disable."
        embed.set_footer(text=footer)
        return embed

    async def build_panel(self, guild: discord.Guild) -> discord.Embed:
        error_status = await self.channel_status(guild, ERROR_LOG_CHANNEL_KEY)
        game_status = await self.channel_status(guild, GAME_CHANNEL_KEY)
        announcement_status = await self.channel_status(guild, ANNOUNCEMENT_CHANNEL_KEY)
        if await self.get_channel_setting_id(guild.id, ANNOUNCEMENT_CHANNEL_KEY) is None:
            if await self.get_configured_channel(guild, GAME_CHANNEL_KEY) is not None:
                announcement_status += "\n↪ Uses the game channel as fallback"
        announcement_status += (
            "\n" + await self.announcement_role_status(guild)
        )

        embed = discord.Embed(
            title="🌿 Idle Grow Server Setup",
            description=(
                "Configure Idle Grow without copying IDs or editing environment variables. "
                "Only server managers can open this panel."
            ),
            color=discord.Color.green(),
        )
        embed.add_field(name="🌿 Main Game Channel", value=game_status, inline=False)
        embed.add_field(name="📢 Announcements", value=announcement_status, inline=False)
        embed.add_field(name="🚨 Error Logging", value=error_status, inline=False)
        embed.add_field(
            name="🌍 World Mode",
            value=await world_mode_status(self.bot.db, guild.id),
            inline=False,
        )
        embed.add_field(name="🔥 Optional Sesh", value=await self.sesh_status(guild), inline=False)
        embed.add_field(name="🤖 Optional AI", value=await self.ai_status(guild), inline=False)
        embed.add_field(
            name="🪪 Profile Signatures",
            value=await self.signature_status(guild),
            inline=False,
        )
        embed.add_field(
            name="📟 Player Notifications",
            value="Players manage private ready-work alerts with `/notifications`.",
            inline=False,
        )
        embed.add_field(
            name="Player Launch",
            value=(
                "Share **`/idle`** as the normal player entry point — it is the only "
                "command there is, and the panel is the whole game."
            ),
            inline=False,
        )
        embed.set_footer(
            text="This private panel expires after 5 minutes. Reopen it anytime from /idle → Settings → Server Setup."
        )
        return embed

    @commands.hybrid_command(name="setup", description="Configure Idle Grow for this server")
    @commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @panel_action("setup", cog="Setup", guild_only=True)
    async def setup_command(self, ctx: commands.Context) -> None:
        ctx = GameResponder.from_context(ctx)
        if not isinstance(ctx.author, discord.Member) or not _can_manage_guild(ctx.author):
            await ctx.send(
                "❌ You need **Manage Server** to configure Idle Grow.", ephemeral=True
            )
            return
        view = SetupView(self, ctx.author.id, ctx.guild.id)
        message = await ctx.send(
            embed=await self.build_panel(ctx.guild),
            view=view,
            ephemeral=True,
        )
        view.message = message


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Setup(bot))
