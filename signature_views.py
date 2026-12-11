"""Profile signature views: platform link buttons and profile settings panels."""

from __future__ import annotations

from typing import Any

import discord

from profile_signature_contracts import FIELD_LABELS, IDENTITY_KEY

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from profile_signatures import ProfileSignatures

from signature_links import (
    PLATFORMS,
    _global_privacy,
    _guild_privacy,
    normalize_platform_entry,
)

class PlatformLinkView(discord.ui.View):
    # Link buttons render 5 per row across 4 rows; anything beyond the
    # cap used to be dropped silently (audit C2), so the view now tracks
    # the overflow and the panel builders surface truncation_notice.
    LINK_BUTTON_LIMIT = 20

    def __init__(
        self,
        entries: list[dict[str, Any]],
        *,
        timeout: float | None = None,
    ) -> None:
        super().__init__(timeout=timeout)
        linkable = [entry for entry in entries if str(entry.get("url") or "")]
        self.total_link_entries = len(linkable)
        self.hidden_link_count = max(0, self.total_link_entries - self.LINK_BUTTON_LIMIT)
        row = 0
        count_in_row = 0
        for entry in linkable:
            if row >= 4:
                break
            self.add_item(
                discord.ui.Button(
                    label=str(entry.get("label") or "Profile")[:80],
                    emoji=str(entry.get("emoji") or "🔗"),
                    style=discord.ButtonStyle.link,
                    url=str(entry.get("url") or ""),
                    row=row,
                )
            )
            count_in_row += 1
            if count_in_row >= 5:
                row += 1
                count_in_row = 0

    @property
    def truncated(self) -> bool:
        return self.hidden_link_count > 0

    @property
    def truncation_notice(self) -> str | None:
        if not self.truncated:
            return None
        return (
            f"🔗 Showing the first {self.LINK_BUTTON_LIMIT} platform links — "
            f"{self.hidden_link_count} more "
            f"{'is' if self.hidden_link_count == 1 else 'are'} not shown as buttons."
        )


class ProfileOwnerView(PlatformLinkView):
    def __init__(
        self,
        cog: "ProfileSignatures",
        owner_id: int,
        guild_id: int,
        entries: list[dict[str, Any]],
    ) -> None:
        super().__init__(entries, timeout=600)
        self.cog = cog
        self.owner_id = int(owner_id)
        self.guild_id = int(guild_id)
        self.message = None
        self.add_item(_OpenProfileSettingsButton(cog, self.owner_id, self.guild_id, row=4))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "❌ Only the profile owner can change these settings.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
        self.stop()


class _OpenProfileSettingsButton(discord.ui.Button):
    def __init__(
        self,
        cog: "ProfileSignatures",
        owner_id: int,
        guild_id: int,
        *,
        row: int,
    ) -> None:
        super().__init__(
            label="Edit Profile & Privacy",
            emoji="⚙️",
            style=discord.ButtonStyle.secondary,
            row=row,
        )
        self.cog = cog
        self.owner_id = owner_id
        self.guild_id = guild_id

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.owner_id or interaction.guild_id != self.guild_id:
            await interaction.response.send_message(
                "❌ These settings belong to another user or server.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        embed, view = await self.cog.build_settings_panel(
            self.guild_id,
            self.owner_id,
        )
        view.message = await interaction.edit_original_response(embed=embed, view=view)


class PlatformEditModal(discord.ui.Modal):
    def __init__(
        self,
        parent: "ProfileSettingsView",
        platform_key: str,
    ) -> None:
        spec = PLATFORMS[platform_key]
        super().__init__(title=f"Edit {spec.label}"[:45])
        self.parent = parent
        self.platform_key = platform_key
        existing = parent.platforms.get(platform_key, {})
        self.username = discord.ui.TextInput(
            label="Username, handle, or account ID",
            default=str(existing.get("username") or "")[:80],
            max_length=80,
            required=True,
        )
        self.profile_url = discord.ui.TextInput(
            label="Official profile URL (optional)",
            default=str(existing.get("url") or "")[:200],
            max_length=200,
            required=False,
            placeholder="Leave blank when the platform has no safe public profile URL",
        )
        self.shared = discord.ui.TextInput(
            label="Show on profile cards? yes or no",
            default="yes" if existing.get("shared", False) else "no",
            max_length=3,
            required=True,
        )
        self.add_item(self.username)
        self.add_item(self.profile_url)
        self.add_item(self.shared)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        share_value = str(self.shared.value).strip().lower()
        if share_value not in {"yes", "no"}:
            await interaction.response.send_message(
                "❌ Enter **yes** or **no** for sharing.",
                ephemeral=True,
            )
            return
        try:
            entry = normalize_platform_entry(
                self.platform_key,
                str(self.username.value),
                str(self.profile_url.value),
                shared=share_value == "yes",
            )
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return
        await self.parent.acknowledge(interaction)
        await self.parent.cog.save_platform(
            self.parent.owner_id,
            self.platform_key,
            entry,
        )
        await self.parent.refresh(interaction)


class CustomPlatformModal(discord.ui.Modal, title="Edit Other Platform"):
    platform_name = discord.ui.TextInput(
        label="Platform name",
        max_length=30,
        required=True,
    )
    username = discord.ui.TextInput(
        label="Username or handle",
        max_length=80,
        required=True,
    )
    shared = discord.ui.TextInput(
        label="Show on profile cards? yes or no",
        default="no",
        max_length=3,
        required=True,
    )

    def __init__(self, parent: "ProfileSettingsView") -> None:
        super().__init__()
        self.parent = parent

    async def on_submit(self, interaction: discord.Interaction) -> None:
        share_value = str(self.shared.value).strip().lower()
        if share_value not in {"yes", "no"}:
            await interaction.response.send_message(
                "❌ Enter **yes** or **no** for sharing.",
                ephemeral=True,
            )
            return
        try:
            entry = normalize_platform_entry(
                "custom",
                str(self.username.value),
                shared=share_value == "yes",
                custom_label=str(self.platform_name.value),
            )
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return
        await self.parent.acknowledge(interaction)
        await self.parent.cog.save_platform(self.parent.owner_id, "custom", entry)
        await self.parent.refresh(interaction)


class PlatformPicker(discord.ui.Select):
    def __init__(self, parent: "ProfileSettingsView") -> None:
        self.parent_view = parent
        options = [
            discord.SelectOption(
                label=spec.label,
                value=key,
                emoji=spec.emoji,
                description=(
                    "Supports a safe profile link"
                    if spec.hosts
                    else "Username only; no guessed profile links"
                ),
            )
            for key, spec in PLATFORMS.items()
        ]
        super().__init__(
            placeholder="Add or edit a gaming/social account…",
            options=options,
            min_values=1,
            max_values=1,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        platform_key = self.values[0]
        if platform_key == "custom":
            await interaction.response.send_modal(CustomPlatformModal(self.parent_view))
            return
        await interaction.response.send_modal(
            PlatformEditModal(self.parent_view, platform_key)
        )


class GlobalVisibilitySelect(discord.ui.Select):
    def __init__(self, parent: "ProfileSettingsView") -> None:
        self.parent_view = parent
        options = [
            discord.SelectOption(
                label=label,
                value=key,
                default=key in parent.global_visible,
            )
            for key, label in FIELD_LABELS.items()
        ]
        super().__init__(
            placeholder="Choose fields visible by default…",
            options=options,
            min_values=0,
            max_values=len(options),
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.parent_view.acknowledge(interaction)
        await self.parent_view.cog.update_global_privacy(
            self.parent_view.owner_id,
            visible_fields=set(self.values),
        )
        await self.parent_view.refresh(interaction)


class ServerHiddenFieldsSelect(discord.ui.Select):
    def __init__(self, parent: "ProfileSettingsView") -> None:
        self.parent_view = parent
        options = [
            discord.SelectOption(
                label=label,
                value=key,
                default=key in parent.server_hidden,
                description="Hide this field in the current server",
            )
            for key, label in FIELD_LABELS.items()
        ]
        super().__init__(
            placeholder="Hide additional fields in this server…",
            options=options,
            min_values=0,
            max_values=len(options),
            row=2,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.parent_view.acknowledge(interaction)
        await self.parent_view.cog.update_server_privacy(
            self.parent_view.guild_id,
            self.parent_view.owner_id,
            hidden_fields=set(self.values),
        )
        await self.parent_view.refresh(interaction)


class RemovePlatformSelect(discord.ui.Select):
    def __init__(self, parent: "ProfileSettingsView") -> None:
        self.parent_view = parent
        options = []
        for key, entry in sorted(parent.platforms.items()):
            platform_key = str(entry.get("platform") or key)
            spec = PLATFORMS.get(platform_key)
            options.append(
                discord.SelectOption(
                    label=str(entry.get("label") or (spec.label if spec else key.title()))[:100],
                    value=key,
                    description=str(entry.get("username") or "")[:100],
                    emoji=spec.emoji if spec else "🔗",
                )
            )
        super().__init__(
            placeholder="Remove a saved platform…",
            options=options[:25],
            min_values=1,
            max_values=1,
            row=3,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.parent_view.acknowledge(interaction)
        await self.parent_view.cog.remove_platform(
            self.parent_view.owner_id,
            self.values[0],
        )
        await self.parent_view.refresh(interaction)


class ProfileSettingsView(discord.ui.View):
    def __init__(
        self,
        cog: "ProfileSignatures",
        owner_id: int,
        guild_id: int,
        account: dict[str, Any],
        profile: dict[str, Any],
    ) -> None:
        super().__init__(timeout=600)
        self.cog = cog
        self.owner_id = int(owner_id)
        self.guild_id = int(guild_id)
        self.message = None
        identity = account.get(IDENTITY_KEY)
        raw_platforms = identity.get("platforms") if isinstance(identity, dict) else {}
        self.platforms = dict(raw_platforms) if isinstance(raw_platforms, dict) else {}
        self.global_enabled, self.global_visible = _global_privacy(account)
        self.server_disabled, self.server_hidden = _guild_privacy(profile)

        self.add_item(PlatformPicker(self))
        self.add_item(GlobalVisibilitySelect(self))
        self.add_item(ServerHiddenFieldsSelect(self))
        if self.platforms:
            self.add_item(RemovePlatformSelect(self))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id or interaction.guild_id != self.guild_id:
            await interaction.response.send_message(
                "❌ This profile settings panel belongs to another user or server.",
                ephemeral=True,
            )
            return False
        return True

    async def acknowledge(self, interaction: discord.Interaction) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer()

    async def on_timeout(self) -> None:
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
        self.stop()

    async def refresh(self, interaction: discord.Interaction) -> None:
        await self.acknowledge(interaction)
        embed, view = await self.cog.build_settings_panel(
            self.guild_id,
            self.owner_id,
        )
        message = await interaction.edit_original_response(embed=embed, view=view)
        # The replacement takes over the panel: it inherits the message and
        # this view stops, so no stale timer or handler lingers behind it.
        view.message = message
        self.stop()

    @discord.ui.button(
        label="Toggle Everywhere",
        emoji="🌐",
        style=discord.ButtonStyle.secondary,
        row=4,
    )
    async def toggle_global(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        await self.acknowledge(interaction)
        await self.cog.update_global_privacy(
            self.owner_id,
            signature_enabled=not self.global_enabled,
        )
        await self.refresh(interaction)

    @discord.ui.button(
        label="Toggle This Server",
        emoji="🏠",
        style=discord.ButtonStyle.secondary,
        row=4,
    )
    async def toggle_server(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        await self.acknowledge(interaction)
        await self.cog.update_server_privacy(
            self.guild_id,
            self.owner_id,
            signature_disabled=not self.server_disabled,
        )
        await self.refresh(interaction)
