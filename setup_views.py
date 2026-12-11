"""Setup wizard views: channel, sesh, AI, and signature configuration panels."""

from __future__ import annotations


import discord

from ai import AI_ENABLED_KEY
from guild_config import ANNOUNCEMENT_CHANNEL_KEY, ERROR_LOG_CHANNEL_KEY
from notification_preferences import (
    ANNOUNCEMENT_ROLE_KEY,
    role_is_mentionable_by_bot,
)
from sesh import ALLOW_ALL_VOICE_ROOMS_KEY as SESH_ALLOW_ALL_KEY, PING_ROLE_ID_KEY as SESH_PING_ROLE_KEY, PRIVATE_CATEGORY_ID_KEY as SESH_PRIVATE_CATEGORY_KEY, SESH_ENABLED_KEY, VOICE_CHANNELS_KEY as SESH_VOICE_CHANNELS_KEY
from profile_signature_contracts import ALL_PROFILE_FIELDS, DEFAULT_SERVER_ALLOWED_FIELDS, FIELD_LABELS, SIGNATURE_ALLOWED_FIELDS_KEY, SIGNATURE_CHANNELS_KEY, SIGNATURE_ENABLED_KEY
from world_modes import ServerWorldModeView, build_server_mode_embed

from typing import TYPE_CHECKING

from setup_shared import (
    ANNOUNCEMENT_CHANNEL,
    GAME_CHANNEL,
    ChannelPurpose,
    _permission_health,
)

if TYPE_CHECKING:
    from setup import Setup


def _select_defaults(ids, value_type: discord.SelectDefaultValueType):
    """Build select default_values from configured snowflake ids.

    Entity selects (channel/role/user) show their current value only when
    it is passed back as a default — the same pattern the hub's player
    picker uses. Unparseable or non-positive entries are dropped.
    """
    defaults = []
    for raw in ids:
        try:
            snowflake = int(raw)
        except (TypeError, ValueError):
            continue
        if snowflake > 0:
            defaults.append(
                discord.SelectDefaultValue(id=snowflake, type=value_type)
            )
    return defaults


class ErrorLogChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, view: "SetupView", *, configured_id: int | None = None) -> None:
        self.setup_view = view
        super().__init__(
            placeholder="Choose an error logging channel…",
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            min_values=1,
            max_values=1,
            row=0,
            default_values=_select_defaults(
                [configured_id] if configured_id else [],
                discord.SelectDefaultValueType.channel,
            ),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        selected = self.values[0]
        resolved = interaction.guild.get_channel(selected.id) if interaction.guild else None
        if not isinstance(resolved, discord.TextChannel):
            await interaction.response.send_message(
                "❌ Choose a text or announcement channel.", ephemeral=True
            )
            return
        await self.setup_view.save_error_channel(interaction, resolved)


class ConfiguredChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, view: "ChannelConfigView", *, configured_id: int | None = None) -> None:
        self.config_view = view
        super().__init__(
            placeholder=f"Choose the {view.purpose.label.lower()}…",
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            min_values=1,
            max_values=1,
            row=0,
            default_values=_select_defaults(
                [configured_id] if configured_id else [],
                discord.SelectDefaultValueType.channel,
            ),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        selected = self.values[0]
        channel = interaction.guild.get_channel(selected.id) if interaction.guild else None
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                "❌ Choose a text or announcement channel.", ephemeral=True
            )
            return
        await self.config_view.save(interaction, channel)


class OwnedSetupView(discord.ui.View):
    def __init__(self, owner_id: int, guild_id: int, *, timeout: float = 300) -> None:
        super().__init__(timeout=timeout)
        self.owner_id = int(owner_id)
        self.guild_id = int(guild_id)
        self.message: (
            discord.InteractionMessage | discord.WebhookMessage | discord.Message | None
        ) = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "❌ Only the person who opened this setup panel can use it.",
                ephemeral=True,
            )
            return False
        if interaction.guild_id != self.guild_id:
            await interaction.response.send_message(
                "❌ This setup panel belongs to another server.", ephemeral=True
            )
            return False
        return True

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class AnnouncementRoleSelect(discord.ui.RoleSelect):
    def __init__(self, view: "ChannelConfigView", *, configured_id: int | None = None) -> None:
        self.config_view = view
        super().__init__(
            placeholder="Optional role to ping for real announcements…",
            min_values=1,
            max_values=1,
            row=3,
            default_values=_select_defaults(
                [configured_id] if configured_id else [],
                discord.SelectDefaultValueType.role,
            ),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        role = self.values[0]
        if guild is None or role.is_default():
            await interaction.response.send_message(
                "❌ Choose a normal server role, not @everyone.",
                ephemeral=True,
            )
            return
        if not role_is_mentionable_by_bot(guild, role):
            await interaction.response.send_message(
                "❌ I cannot mention that role. Make the role mentionable or update my "
                "server permissions, then try again.",
                ephemeral=True,
            )
            return
        # The panel re-renders with this same view after the save, so the
        # picker must already carry the newly picked value as its default.
        self.default_values = _select_defaults(
            [role.id], discord.SelectDefaultValueType.role
        )
        await self.config_view.cog.set_channel_setting(
            guild.id,
            ANNOUNCEMENT_ROLE_KEY,
            role.id,
        )
        await interaction.response.edit_message(
            embed=await self.config_view.cog.build_channel_panel(
                guild,
                self.config_view.purpose,
            ),
            view=self.config_view,
        )


class ClearAnnouncementRoleButton(discord.ui.Button):
    def __init__(self, view: "ChannelConfigView") -> None:
        super().__init__(
            label="Clear Ping Role",
            emoji="🔕",
            style=discord.ButtonStyle.danger,
            row=4,
        )
        self.config_view = view

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.",
                ephemeral=True,
            )
            return
        await self.config_view.cog.set_channel_setting(
            guild.id,
            ANNOUNCEMENT_ROLE_KEY,
            None,
        )
        for item in self.config_view.children:
            if isinstance(item, AnnouncementRoleSelect):
                item.default_values = []
        await interaction.response.edit_message(
            embed=await self.config_view.cog.build_channel_panel(
                guild,
                self.config_view.purpose,
            ),
            view=self.config_view,
        )


class ChannelConfigView(OwnedSetupView):
    def __init__(
        self,
        cog: "Setup",
        owner_id: int,
        guild_id: int,
        purpose: ChannelPurpose,
        *,
        configured_channel: int | None = None,
        configured_role_id: int | None = None,
    ) -> None:
        super().__init__(owner_id, guild_id)
        self.cog = cog
        self.purpose = purpose
        self.add_item(
            ConfiguredChannelSelect(self, configured_id=configured_channel)
        )
        if self.purpose.key == ANNOUNCEMENT_CHANNEL_KEY:
            self.add_item(
                AnnouncementRoleSelect(self, configured_id=configured_role_id)
            )
            self.add_item(ClearAnnouncementRoleButton(self))

    async def save(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ) -> None:
        guild = interaction.guild
        if guild is None or guild.me is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        healthy, missing = _permission_health(channel, guild.me)
        if not healthy:
            await interaction.response.send_message(
                "❌ I cannot use that channel yet. Missing: **"
                + ", ".join(missing)
                + "**.",
                ephemeral=True,
            )
            return
        await self.cog.set_channel_setting(guild.id, self.purpose.key, channel.id)
        # The panel re-renders with this same view after the save, so the
        # picker must already carry the newly saved value as its default.
        for item in self.children:
            if isinstance(item, ConfiguredChannelSelect):
                item.default_values = _select_defaults(
                    [channel.id], discord.SelectDefaultValueType.channel
                )
        await interaction.response.edit_message(
            embed=await self.cog.build_channel_panel(guild, self.purpose),
            view=self,
        )

    @discord.ui.button(
        label="Use This Channel",
        emoji="📍",
        style=discord.ButtonStyle.primary,
        row=1,
    )
    async def use_current_channel(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                "❌ Open this panel in a server text or announcement channel.",
                ephemeral=True,
            )
            return
        await self.save(interaction, channel)

    @discord.ui.button(
        label="Create Channel",
        emoji="➕",
        style=discord.ButtonStyle.success,
        row=1,
    )
    async def create_channel(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None or guild.me is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        if not guild.me.guild_permissions.manage_channels:
            await interaction.response.send_message(
                f"❌ I need **Manage Channels** to create `{self.purpose.create_name}`.",
                ephemeral=True,
            )
            return
        channel = discord.utils.get(guild.text_channels, name=self.purpose.create_name)
        if channel is None:
            overwrites = {
                guild.me: discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    embed_links=True,
                    read_message_history=True,
                )
            }
            try:
                channel = await guild.create_text_channel(
                    self.purpose.create_name,
                    overwrites=overwrites,
                    reason=f"Idle Grow setup by {interaction.user}",
                )
            except discord.HTTPException as exc:
                await interaction.response.send_message(
                    f"❌ I could not create the channel: {exc}", ephemeral=True
                )
                return
        await self.save(interaction, channel)

    @discord.ui.button(
        label="Send Test",
        emoji="🧪",
        style=discord.ButtonStyle.secondary,
        row=2,
    )
    async def send_test(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        channel = (
            await self.cog.get_configured_channel(guild, self.purpose.key)
            if guild is not None
            else None
        )
        if channel is None:
            await interaction.response.send_message(
                f"❌ Choose a healthy {self.purpose.label.lower()} first.",
                ephemeral=True,
            )
            return
        try:
            await channel.send(
                embed=discord.Embed(
                    title=self.purpose.test_title,
                    description=self.purpose.test_description,
                    color=discord.Color.green(),
                ),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                f"❌ The test failed: {exc}", ephemeral=True
            )
            return
        await interaction.response.send_message(
            f"✅ Test sent to {channel.mention}.", ephemeral=True
        )

    @discord.ui.button(
        label="Disable",
        emoji="🔕",
        style=discord.ButtonStyle.danger,
        row=2,
    )
    async def disable(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        await self.cog.set_channel_setting(guild.id, self.purpose.key, None)
        for item in self.children:
            if isinstance(item, ConfiguredChannelSelect):
                item.default_values = []
        await interaction.response.edit_message(
            embed=await self.cog.build_channel_panel(guild, self.purpose),
            view=self,
        )


class SeshVoiceSelect(discord.ui.ChannelSelect):
    def __init__(self, view: "SeshSetupView", *, configured_ids=()) -> None:
        self.sesh_view = view
        super().__init__(
            placeholder="Choose specific Sesh voice rooms…",
            channel_types=[discord.ChannelType.voice, discord.ChannelType.stage_voice],
            min_values=1,
            max_values=25,
            row=0,
            default_values=_select_defaults(
                list(configured_ids)[:25],
                discord.SelectDefaultValueType.channel,
            ),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        channel_ids = []
        for selected in self.values:
            channel = guild.get_channel(selected.id)
            if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
                channel_ids.append(channel.id)
        if not channel_ids:
            await interaction.response.send_message(
                "❌ Choose at least one usable voice or stage channel.", ephemeral=True
            )
            return
        # The panel re-renders with this same view after the save, so the
        # picker must already carry the newly picked values as defaults.
        self.default_values = _select_defaults(
            channel_ids, discord.SelectDefaultValueType.channel
        )
        await self.sesh_view.cog.update_sesh_config(
            guild.id,
            **{
                SESH_VOICE_CHANNELS_KEY: channel_ids,
                SESH_ALLOW_ALL_KEY: False,
            },
        )
        await self.sesh_view.refresh(interaction)


class SeshRoleSelect(discord.ui.RoleSelect):
    def __init__(self, view: "SeshSetupView", *, configured_id: int | None = None) -> None:
        self.sesh_view = view
        super().__init__(
            placeholder="Optional role to ping when a Sesh starts…",
            min_values=1,
            max_values=1,
            row=1,
            default_values=_select_defaults(
                [configured_id] if configured_id else [],
                discord.SelectDefaultValueType.role,
            ),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        role = self.values[0]
        if guild is None or role.is_default():
            await interaction.response.send_message(
                "❌ Choose a normal server role, not @everyone.", ephemeral=True
            )
            return
        self.default_values = _select_defaults(
            [role.id], discord.SelectDefaultValueType.role
        )
        await self.sesh_view.cog.update_sesh_config(
            guild.id,
            **{SESH_PING_ROLE_KEY: role.id},
        )
        await self.sesh_view.refresh(interaction)


class SeshCategorySelect(discord.ui.ChannelSelect):
    def __init__(self, view: "SeshSetupView", *, configured_id: int | None = None) -> None:
        self.sesh_view = view
        super().__init__(
            placeholder="Optional category for temporary private rooms…",
            channel_types=[discord.ChannelType.category],
            min_values=1,
            max_values=1,
            row=2,
            default_values=_select_defaults(
                [configured_id] if configured_id else [],
                discord.SelectDefaultValueType.channel,
            ),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        selected = self.values[0]
        category = guild.get_channel(selected.id) if guild else None
        if not isinstance(category, discord.CategoryChannel):
            await interaction.response.send_message(
                "❌ Choose a server category.", ephemeral=True
            )
            return
        self.default_values = _select_defaults(
            [category.id], discord.SelectDefaultValueType.channel
        )
        await self.sesh_view.cog.update_sesh_config(
            guild.id,
            **{SESH_PRIVATE_CATEGORY_KEY: category.id},
        )
        await self.sesh_view.refresh(interaction)


class SeshSetupView(OwnedSetupView):
    def __init__(
        self,
        cog: "Setup",
        owner_id: int,
        guild_id: int,
        *,
        sesh_config: dict | None = None,
    ) -> None:
        super().__init__(owner_id, guild_id)
        self.cog = cog
        config = sesh_config or {}
        self.add_item(
            SeshVoiceSelect(
                self,
                configured_ids=config.get(SESH_VOICE_CHANNELS_KEY) or [],
            )
        )
        self.add_item(
            SeshRoleSelect(self, configured_id=config.get(SESH_PING_ROLE_KEY))
        )
        self.add_item(
            SeshCategorySelect(
                self, configured_id=config.get(SESH_PRIVATE_CATEGORY_KEY)
            )
        )

    async def refresh(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        await interaction.response.edit_message(
            embed=await self.cog.build_sesh_panel(guild),
            view=self,
        )

    @discord.ui.button(
        label="Enable Sesh",
        emoji="🌿",
        style=discord.ButtonStyle.success,
        row=3,
    )
    async def enable_sesh(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        config = await self.cog.get_sesh_config(guild.id)
        if not config.get(SESH_ALLOW_ALL_KEY) and not config.get(SESH_VOICE_CHANNELS_KEY):
            await interaction.response.send_message(
                "❌ Choose specific voice rooms or press **Allow All Voice Rooms** first.",
                ephemeral=True,
            )
            return
        await self.cog.update_sesh_config(guild.id, **{SESH_ENABLED_KEY: True})
        await self.refresh(interaction)

    @discord.ui.button(
        label="Allow All Voice Rooms",
        emoji="🔊",
        style=discord.ButtonStyle.primary,
        row=3,
    )
    async def allow_all_voice_rooms(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        await self.cog.update_sesh_config(
            guild.id,
            **{
                SESH_ALLOW_ALL_KEY: True,
                SESH_VOICE_CHANNELS_KEY: [],
            },
        )
        for item in self.children:
            if isinstance(item, SeshVoiceSelect):
                item.default_values = []
        await self.refresh(interaction)

    @discord.ui.button(
        label="Disable Sesh",
        emoji="🛑",
        style=discord.ButtonStyle.danger,
        row=3,
    )
    async def disable_sesh(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        await self.cog.update_sesh_config(guild.id, **{SESH_ENABLED_KEY: False})
        sesh_cog = self.cog.bot.get_cog("Sesh")
        ended = 0
        if sesh_cog is not None and hasattr(sesh_cog, "end_guild_sessions"):
            ended = await sesh_cog.end_guild_sessions(
                guild.id,
                reason="disabled_by_server_manager",
            )
        await interaction.edit_original_response(
            embed=await self.cog.build_sesh_panel(guild),
            view=self,
        )
        await interaction.followup.send(
            f"✅ Sesh disabled. Cleaned up {ended} active session(s).",
            ephemeral=True,
        )

    @discord.ui.button(
        label="Clear Ping Role",
        emoji="🔕",
        style=discord.ButtonStyle.secondary,
        row=4,
    )
    async def clear_ping_role(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        await self.cog.update_sesh_config(guild.id, **{SESH_PING_ROLE_KEY: None})
        for item in self.children:
            if isinstance(item, SeshRoleSelect):
                item.default_values = []
        await self.refresh(interaction)

    @discord.ui.button(
        label="Disable Private Rooms",
        emoji="🔓",
        style=discord.ButtonStyle.secondary,
        row=4,
    )
    async def clear_private_category(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        await self.cog.update_sesh_config(
            guild.id,
            **{SESH_PRIVATE_CATEGORY_KEY: None},
        )
        for item in self.children:
            if isinstance(item, SeshCategorySelect):
                item.default_values = []
        await self.refresh(interaction)


class AISetupView(OwnedSetupView):
    def __init__(self, cog: "Setup", owner_id: int, guild_id: int) -> None:
        super().__init__(owner_id, guild_id)
        self.cog = cog

    async def refresh(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        await interaction.response.edit_message(
            embed=await self.cog.build_ai_panel(guild),
            view=self,
        )

    @discord.ui.button(
        label="Enable AI",
        emoji="🤖",
        style=discord.ButtonStyle.success,
        row=0,
    )
    async def enable_ai(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        ai_cog = self.cog.bot.get_cog("AI")
        if ai_cog is None or not hasattr(ai_cog, "service_health"):
            await interaction.response.send_message(
                "❌ Idle Grow AI is not loaded on the bot host.", ephemeral=True
            )
            return
        healthy, detail = ai_cog.service_health()
        if not healthy:
            await interaction.response.send_message(
                f"❌ Idle Grow AI cannot be enabled yet: **{detail}**.",
                ephemeral=True,
            )
            return
        await self.cog.update_ai_config(guild.id, **{AI_ENABLED_KEY: True})
        await self.refresh(interaction)

    @discord.ui.button(
        label="Test AI",
        emoji="🧪",
        style=discord.ButtonStyle.primary,
        row=0,
    )
    async def test_ai(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        ai_cog = self.cog.bot.get_cog("AI")
        if ai_cog is None or not hasattr(ai_cog, "request_reply"):
            await interaction.response.send_message(
                "❌ Idle Grow AI is not loaded on the bot host.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            reply = await ai_cog.request_reply(
                guild.id,
                "Reply only with: Idle Grow AI is ready.",
                health_test=True,
            )
        except Exception as exc:
            public_message = getattr(
                exc,
                "public_message",
                "❌ Idle Grow AI test failed. Check the configured error log.",
            )
            await interaction.followup.send(public_message, ephemeral=True)
            return
        await interaction.followup.send(
            f"✅ Private health test passed. Provider reply: **{reply[:300]}**",
            ephemeral=True,
        )

    @discord.ui.button(
        label="Disable AI",
        emoji="🔕",
        style=discord.ButtonStyle.danger,
        row=0,
    )
    async def disable_ai(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        await self.cog.update_ai_config(guild.id, **{AI_ENABLED_KEY: False})
        await self.refresh(interaction)



class SignatureChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, view: "SignatureSetupView", *, configured_ids=()) -> None:
        self.signature_view = view
        super().__init__(
            placeholder="Choose profile-signature channels…",
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            min_values=1,
            max_values=25,
            row=0,
            default_values=_select_defaults(
                list(configured_ids)[:25],
                discord.SelectDefaultValueType.channel,
            ),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None or guild.me is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        selected_ids: list[int] = []
        missing_by_channel: list[str] = []
        for selected in self.values:
            channel = guild.get_channel(selected.id)
            if not isinstance(channel, discord.TextChannel):
                continue
            healthy, missing = _permission_health(channel, guild.me)
            if healthy:
                selected_ids.append(channel.id)
            else:
                missing_by_channel.append(
                    f"{channel.mention}: {', '.join(missing)}"
                )
        if missing_by_channel:
            await interaction.response.send_message(
                "❌ Fix these channel permissions first:\n"
                + "\n".join(missing_by_channel[:10]),
                ephemeral=True,
            )
            return
        if not selected_ids:
            await interaction.response.send_message(
                "❌ Choose at least one usable text or announcement channel.",
                ephemeral=True,
            )
            return
        await interaction.response.defer()
        await self.signature_view.cog.update_signature_config(
            guild.id,
            **{SIGNATURE_CHANNELS_KEY: selected_ids},
        )
        signature_cog = self.signature_view.cog.bot.get_cog("ProfileSignatures")
        if signature_cog is not None and hasattr(
            signature_cog, "sync_guild_configuration"
        ):
            await signature_cog.sync_guild_configuration(guild)
        config = await self.signature_view.cog.get_signature_config(guild.id)
        view = SignatureSetupView(
            self.signature_view.cog,
            interaction.user.id,
            guild.id,
            config,
        )
        message = await interaction.edit_original_response(
            embed=await self.signature_view.cog.build_signature_panel(guild),
            view=view,
        )
        self.signature_view._adopt_replacement(view, message)


class SignatureFieldSelect(discord.ui.Select):
    def __init__(self, view: "SignatureSetupView", selected: set[str]) -> None:
        self.signature_view = view
        options = [
            discord.SelectOption(
                label=FIELD_LABELS[key],
                value=key,
                default=key in selected,
            )
            for key in ALL_PROFILE_FIELDS
        ]
        super().__init__(
            placeholder="Choose fields permitted in signature cards…",
            options=options,
            min_values=1,
            max_values=len(options),
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        await interaction.response.defer()
        await self.signature_view.cog.update_signature_config(
            guild.id,
            **{SIGNATURE_ALLOWED_FIELDS_KEY: list(self.values)},
        )
        signature_cog = self.signature_view.cog.bot.get_cog("ProfileSignatures")
        if signature_cog is not None and hasattr(
            signature_cog, "invalidate_guild_cards"
        ):
            await signature_cog.invalidate_guild_cards(guild)
        config = await self.signature_view.cog.get_signature_config(guild.id)
        view = SignatureSetupView(
            self.signature_view.cog,
            interaction.user.id,
            guild.id,
            config,
        )
        message = await interaction.edit_original_response(
            embed=await self.signature_view.cog.build_signature_panel(guild),
            view=view,
        )
        self.signature_view._adopt_replacement(view, message)


class SignatureSetupView(OwnedSetupView):
    def __init__(
        self,
        cog: "Setup",
        owner_id: int,
        guild_id: int,
        config: dict,
    ) -> None:
        super().__init__(owner_id, guild_id)
        self.cog = cog
        raw_allowed = config.get(
            SIGNATURE_ALLOWED_FIELDS_KEY,
            DEFAULT_SERVER_ALLOWED_FIELDS,
        )
        selected = {
            str(value)
            for value in raw_allowed
            if str(value) in FIELD_LABELS
        }
        if not selected:
            selected = set(DEFAULT_SERVER_ALLOWED_FIELDS)
        self.add_item(
            SignatureChannelSelect(
                self,
                configured_ids=config.get(SIGNATURE_CHANNELS_KEY) or [],
            )
        )
        self.add_item(SignatureFieldSelect(self, selected))

    def _adopt_replacement(
        self,
        view: "SignatureSetupView",
        message=None,
    ) -> None:
        """Hand this panel's message to its replacement view and stop this
        one. A replaced view that is never stopped keeps its timeout timer:
        when it fires, its on_timeout would re-render its stale, disabled
        panel over the live replacement."""
        view.message = message if message is not None else self.message
        self.stop()

    async def refresh(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        config = await self.cog.get_signature_config(guild.id)
        view = SignatureSetupView(
            self.cog,
            interaction.user.id,
            guild.id,
            config,
        )
        await interaction.response.edit_message(
            embed=await self.cog.build_signature_panel(guild),
            view=view,
        )
        self._adopt_replacement(view)

    @discord.ui.button(
        label="Enable Signatures",
        emoji="🪪",
        style=discord.ButtonStyle.success,
        row=2,
    )
    async def enable_signatures(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        healthy_channels = await self.cog.signature_channels(guild)
        if not healthy_channels:
            await interaction.response.send_message(
                "❌ Select at least one healthy signature channel first.",
                ephemeral=True,
            )
            return
        await interaction.response.defer()
        await self.cog.update_signature_config(
            guild.id,
            **{SIGNATURE_ENABLED_KEY: True},
        )
        signature_cog = self.cog.bot.get_cog("ProfileSignatures")
        if signature_cog is not None and hasattr(
            signature_cog, "sync_guild_configuration"
        ):
            await signature_cog.sync_guild_configuration(guild)
        config = await self.cog.get_signature_config(guild.id)
        view = SignatureSetupView(
            self.cog,
            interaction.user.id,
            guild.id,
            config,
        )
        message = await interaction.edit_original_response(
            embed=await self.cog.build_signature_panel(guild),
            view=view,
        )
        self._adopt_replacement(view, message)

    @discord.ui.button(
        label="Use This Channel",
        emoji="📍",
        style=discord.ButtonStyle.primary,
        row=2,
    )
    async def use_this_channel(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        channel = interaction.channel
        if (
            guild is None
            or guild.me is None
            or not isinstance(channel, discord.TextChannel)
        ):
            await interaction.response.send_message(
                "❌ Open this panel in a server text or announcement channel.",
                ephemeral=True,
            )
            return
        healthy, missing = _permission_health(channel, guild.me)
        if not healthy:
            await interaction.response.send_message(
                "❌ I cannot use this channel yet. Missing: **"
                + ", ".join(missing)
                + "**.",
                ephemeral=True,
            )
            return
        config = await self.cog.get_signature_config(guild.id)
        channel_ids = {
            int(value)
            for value in config.get(SIGNATURE_CHANNELS_KEY, [])
            if str(value).isdigit()
        }
        channel_ids.add(channel.id)
        await self.cog.update_signature_config(
            guild.id,
            **{SIGNATURE_CHANNELS_KEY: sorted(channel_ids)},
        )
        await self.refresh(interaction)

    @discord.ui.button(
        label="Disable Signatures",
        emoji="🔕",
        style=discord.ButtonStyle.danger,
        row=2,
    )
    async def disable_signatures(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        await interaction.response.defer()
        await self.cog.update_signature_config(
            guild.id,
            **{SIGNATURE_ENABLED_KEY: False},
        )
        signature_cog = self.cog.bot.get_cog("ProfileSignatures")
        if signature_cog is not None and hasattr(signature_cog, "disable_guild"):
            await signature_cog.disable_guild(guild)
        config = await self.cog.get_signature_config(guild.id)
        view = SignatureSetupView(
            self.cog,
            interaction.user.id,
            guild.id,
            config,
        )
        message = await interaction.edit_original_response(
            embed=await self.cog.build_signature_panel(guild),
            view=view,
        )
        self._adopt_replacement(view, message)
        await interaction.followup.send(
            "✅ Live profile signatures are disabled and existing bot cards were cleaned up.",
            ephemeral=True,
        )


class SetupView(OwnedSetupView):
    def __init__(
        self,
        cog: "Setup",
        owner_id: int,
        guild_id: int,
        *,
        error_channel: int | None = None,
    ) -> None:
        super().__init__(owner_id, guild_id)
        self.cog = cog
        self.add_item(ErrorLogChannelSelect(self, configured_id=error_channel))

    async def save_error_channel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ) -> None:
        guild = interaction.guild
        if guild is None or guild.me is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        healthy, missing = _permission_health(channel, guild.me)
        if not healthy:
            await interaction.response.send_message(
                "❌ I cannot use that channel yet. Missing: **"
                + ", ".join(missing)
                + "**.",
                ephemeral=True,
            )
            return
        await self.cog.set_channel_setting(guild.id, ERROR_LOG_CHANNEL_KEY, channel.id)
        # The panel re-renders with this same view after the save, so the
        # picker must already carry the newly saved value as its default.
        for item in self.children:
            if isinstance(item, ErrorLogChannelSelect):
                item.default_values = _select_defaults(
                    [channel.id], discord.SelectDefaultValueType.channel
                )
        await interaction.response.edit_message(
            embed=await self.cog.build_panel(guild),
            view=self,
        )

    @discord.ui.button(
        label="Use This Channel",
        emoji="📍",
        style=discord.ButtonStyle.primary,
        row=1,
    )
    async def use_current_channel(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                "❌ Open `/setup` in a server text or announcement channel to use this option.",
                ephemeral=True,
            )
            return
        await self.save_error_channel(interaction, channel)

    @discord.ui.button(
        label="Create Log Channel",
        emoji="➕",
        style=discord.ButtonStyle.success,
        row=1,
    )
    async def create_log_channel(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None or guild.me is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        if not guild.me.guild_permissions.manage_channels:
            await interaction.response.send_message(
                "❌ I need **Manage Channels** to create `idle-grow-logs`.",
                ephemeral=True,
            )
            return
        channel = discord.utils.get(guild.text_channels, name="idle-grow-logs")
        if channel is None:
            overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                guild.me: discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    embed_links=True,
                    read_message_history=True,
                ),
            }
            if isinstance(interaction.user, discord.Member):
                overwrites[interaction.user] = discord.PermissionOverwrite(
                    view_channel=True,
                    read_message_history=True,
                    send_messages=True,
                )
            try:
                channel = await guild.create_text_channel(
                    "idle-grow-logs",
                    overwrites=overwrites,
                    reason=f"Idle Grow setup by {interaction.user}",
                )
            except discord.HTTPException as exc:
                await interaction.response.send_message(
                    f"❌ I could not create the channel: {exc}", ephemeral=True
                )
                return
        await self.save_error_channel(interaction, channel)

    @discord.ui.button(
        label="Send Test",
        emoji="🧪",
        style=discord.ButtonStyle.secondary,
        row=2,
    )
    async def send_test(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        channel = (
            await self.cog.get_configured_channel(guild, ERROR_LOG_CHANNEL_KEY)
            if guild is not None
            else None
        )
        if channel is None:
            await interaction.response.send_message(
                "❌ Choose a healthy error logging channel first.", ephemeral=True
            )
            return
        try:
            await channel.send(
                embed=discord.Embed(
                    title="✅ Idle Grow Error Logging Test",
                    description="This server's error logging channel is configured correctly.",
                    color=discord.Color.green(),
                )
            )
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                f"❌ The test failed: {exc}", ephemeral=True
            )
            return
        await interaction.response.send_message(
            f"✅ Test sent to {channel.mention}.", ephemeral=True
        )

    @discord.ui.button(
        label="Disable Logging",
        emoji="🔕",
        style=discord.ButtonStyle.danger,
        row=2,
    )
    async def disable_logging(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        await self.cog.set_channel_setting(guild.id, ERROR_LOG_CHANNEL_KEY, None)
        for item in self.children:
            if isinstance(item, ErrorLogChannelSelect):
                item.default_values = []
        await interaction.response.edit_message(
            embed=await self.cog.build_panel(guild),
            view=self,
        )

    async def open_channel_panel(
        self,
        interaction: discord.Interaction,
        purpose: ChannelPurpose,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        configured_role_id = None
        if purpose.key == ANNOUNCEMENT_CHANNEL_KEY:
            configured_role_id = await self.cog.get_channel_setting_id(
                guild.id, ANNOUNCEMENT_ROLE_KEY
            )
        view = ChannelConfigView(
            self.cog,
            interaction.user.id,
            guild.id,
            purpose,
            configured_channel=await self.cog.get_channel_setting_id(
                guild.id, purpose.key
            ),
            configured_role_id=configured_role_id,
        )
        await interaction.response.send_message(
            embed=await self.cog.build_channel_panel(guild, purpose),
            view=view,
            ephemeral=True,
        )
        view.message = await interaction.original_response()

    @discord.ui.button(
        label="Game Channel",
        emoji="🌿",
        style=discord.ButtonStyle.secondary,
        row=3,
    )
    async def game_channel(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        await self.open_channel_panel(interaction, GAME_CHANNEL)

    @discord.ui.button(
        label="Announcements",
        emoji="📢",
        style=discord.ButtonStyle.secondary,
        row=3,
    )
    async def announcement_channel(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        await self.open_channel_panel(interaction, ANNOUNCEMENT_CHANNEL)

    @discord.ui.button(
        label="World Mode",
        emoji="🌍",
        style=discord.ButtonStyle.secondary,
        row=3,
    )
    async def world_mode_setup(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        world_modes = self.cog.bot.get_cog("WorldModes")
        if world_modes is None:
            await interaction.response.send_message(
                "❌ World mode controls are unavailable.", ephemeral=True
            )
            return
        view = ServerWorldModeView(world_modes, interaction.user.id, guild.id)
        await interaction.response.send_message(
            embed=await build_server_mode_embed(self.cog.bot.db, guild),
            view=view,
            ephemeral=True,
        )
        view.message = await interaction.original_response()

    @discord.ui.button(
        label="Optional Sesh",
        emoji="🔥",
        style=discord.ButtonStyle.secondary,
        row=4,
    )
    async def sesh_setup(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        view = SeshSetupView(
            self.cog,
            interaction.user.id,
            guild.id,
            sesh_config=await self.cog.get_sesh_config(guild.id),
        )
        await interaction.response.send_message(
            embed=await self.cog.build_sesh_panel(guild),
            view=view,
            ephemeral=True,
        )
        view.message = await interaction.original_response()

    @discord.ui.button(
        label="Optional AI",
        emoji="🤖",
        style=discord.ButtonStyle.secondary,
        row=4,
    )
    async def ai_setup(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        view = AISetupView(self.cog, interaction.user.id, guild.id)
        await interaction.response.send_message(
            embed=await self.cog.build_ai_panel(guild),
            view=view,
            ephemeral=True,
        )
        view.message = await interaction.original_response()




    @discord.ui.button(
        label="Profile Signatures",
        emoji="🪪",
        style=discord.ButtonStyle.secondary,
        row=4,
    )
    async def profile_signatures_setup(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "❌ Server context is unavailable.", ephemeral=True
            )
            return
        config = await self.cog.get_signature_config(guild.id)
        view = SignatureSetupView(
            self.cog,
            interaction.user.id,
            guild.id,
            config,
        )
        await interaction.response.send_message(
            embed=await self.cog.build_signature_panel(guild),
            view=view,
            ephemeral=True,
        )
        view.message = await interaction.original_response()
