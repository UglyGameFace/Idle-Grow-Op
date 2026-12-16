from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from types import SimpleNamespace

import discord
from discord.ext import commands

from economy import ShopView
from hub_components import (
    HUB_DYNAMIC_ITEM_TYPES,
    HubActionButton,
    HubActionModal,
    HubAuctionListModal,
    HubBidModal,
    HubCasinoBetModal,
    HubCasinoGameSelect,
    HubChatModal,
    HubConcentrateSelect,
    HubCrewCreateModal,
    HubCrewDepositModal,
    HubCrewWithdrawModal,
    HubCrewJoinModal,
    HubLaunderModal,
    HubPageSelect,
    HubPlantQuantitySelect,
    HubProcessModal,
    HubSeedSelect,
    HubStealTargetSelect,
)
from panel_actions import GUARD, PANEL_ACTIONS, ActionDenied, ActionOnCooldown
from responder import GameResponder
from game_data import GROWTH_CYCLES
from market_core import market_board
from hub_shared import (
    CASINO_GAMES,
    HUB_LOCKED_PANEL_COMMANDS,
    HUB_PAGES,
    HUB_SINGLE_FLIGHT_ACTIONS,
    SAFE_HUB_COMMANDS,
    _cash,
    _keno_bet_token,
    _positive_int,
    _sum_mapping,
    hub_custom_id,
    parse_hub_custom_id,
)
from notification_preferences import NotificationPreferencesView
from onboarding import choose_onboarding_step
from persistence_context import GuildContextRequired, require_guild_id
from plant_lifecycle import MAX_PLANTS_PER_ACTION, plant_is_ready, plant_ready_at
from progression_core import (
    PRESTIGE_REQUIRED_LEVEL,
    daily_claimed_today,
    prestige_level,
    prestige_multiplier,
    xp_needed_for_level,
)
from player_ui_errors import report_player_ui_error
from utils import inv_get
from world_modes import effective_pot_capacity, resolve_game_scope


logger = logging.getLogger(__name__)

# Public surface: the hub's components and shared constants live in
# hub_components / hub_shared (the command responder lives in responder.py);
# they are re-exported here so existing imports (and the test suite) keep working.
__all__ = [
    "CASINO_GAMES",
    "GameHub",
    "GameHubView",
    "HUB_PAGES",
    "HUB_SINGLE_FLIGHT_ACTIONS",
    "HubActionButton",
    "HubActionModal",
    "HubAuctionListModal",
    "HubBidModal",
    "HubCasinoBetModal",
    "HubCasinoGameSelect",
    "HubConcentrateSelect",
    "HubCrewCreateModal",
    "HubCrewDepositModal",
    "HubCrewWithdrawModal",
    "HubCrewJoinModal",
    "GameResponder",
    "HubLaunderModal",
    "HubPageSelect",
    "HubPlantQuantitySelect",
    "HubProcessModal",
    "HubSeedSelect",
    "HubStealTargetSelect",
    "SAFE_HUB_COMMANDS",
    "_keno_bet_token",
]


class GameHubView(discord.ui.View):
    def __init__(
        self,
        cog: "GameHub",
        owner_id: int,
        guild_id: int,
        *,
        page: str = "home",
        timeout: float = 600,
    ) -> None:
        super().__init__(timeout=timeout)
        self.cog = cog
        self.owner_id = int(owner_id)
        self.guild_id = int(guild_id)
        valid_pages = {key for key, _label, _emoji in HUB_PAGES}
        self.page = page if page in valid_pages else "home"
        self.selected_seed: str | None = None
        self.selected_plant_quantity: str = "1"
        self.selected_concentrate: str | None = None
        self.selected_steal_target = None
        self.selected_casino_game: str | None = None
        self.message = None
        # One action lock per panel (guild + owner), shared by the live
        # view and any view rehydrated by the persistent dispatch path
        # after a restart, so the single-flight guarantee survives both.
        panel_lock = getattr(cog, "panel_lock", None)
        self._action_lock = (
            panel_lock(self.guild_id, self.owner_id)
            if callable(panel_lock)
            else asyncio.Lock()
        )
        # Task currently holding _action_lock through _hold_action_lock;
        # lets the run path recognise a lock its own dispatch already took
        # (button path) instead of deadlocking or double-acquiring (D3).
        self._action_lock_owner: asyncio.Task | None = None

    @contextlib.asynccontextmanager
    async def _hold_action_lock(self):
        current = asyncio.current_task()
        if self._action_lock_owner is current:
            yield
            return
        async with self._action_lock:
            self._action_lock_owner = current
            try:
                yield
            finally:
                self._action_lock_owner = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id or interaction.guild_id != self.guild_id:
            await interaction.response.send_message(
                "❌ This game panel belongs to another player or server.",
                ephemeral=True,
            )
            return False
        if self._action_lock.locked() and not self._is_navigation_interaction(interaction):
            await interaction.response.send_message(
                "⏳ Your previous game action is still finishing. No duplicate action was started.",
                ephemeral=True,
            )
            return False
        return True

    @staticmethod
    def _is_navigation_interaction(interaction: discord.Interaction) -> bool:
        """True when the press only navigates the panel (audit finding D2).

        Selects, Refresh and Close never mutate game state, so they stay
        usable while an action holds the single-flight lock; only action
        buttons are single-flighted. Anything that cannot be positively
        identified as navigation is treated as an action (lock applies).
        """
        data = getattr(interaction, "data", None)
        if not isinstance(data, dict):
            return False
        parsed = parse_hub_custom_id(data.get("custom_id"))
        if parsed is None:
            return False
        _guild_id, _owner_id, kind, action = parsed
        if kind != "act":
            return True
        return action in {"refresh", "close"}

    async def state(self):
        return await self.cog.state(self.guild_id, self.owner_id)

    @staticmethod
    def _interaction_age_seconds(interaction: discord.Interaction) -> float | None:
        created_at = getattr(interaction, "created_at", None)
        if created_at is None:
            return None
        try:
            return max(0.0, time.time() - created_at.timestamp())
        except (AttributeError, TypeError, ValueError):
            return None

    async def _reject_duplicate_action(
        self,
        interaction: discord.Interaction,
    ) -> None:
        message = "⏳ Your previous game action is still finishing. No duplicate action was started."
        if not interaction.response.is_done():
            await interaction.response.send_message(message, ephemeral=True)
            return
        followup = getattr(interaction, "followup", None)
        if followup is not None:
            await followup.send(message, ephemeral=True)

    async def _reject_replayed_action(
        self,
        interaction: discord.Interaction,
    ) -> None:
        message = "⏳ That press was already handled. No duplicate action was started."
        if not interaction.response.is_done():
            await interaction.response.send_message(message, ephemeral=True)
            return
        followup = getattr(interaction, "followup", None)
        if followup is not None:
            await followup.send(message, ephemeral=True)

    async def dispatch_action(
        self,
        interaction: discord.Interaction,
        action: str,
    ) -> None:
        if action not in HUB_SINGLE_FLIGHT_ACTIONS:
            return await self.handle_action(interaction, action)
        if self._action_lock.locked():
            return await self._reject_duplicate_action(interaction)

        async with self._hold_action_lock():
            busy_button = next(
                (
                    item
                    for item in self.children
                    if isinstance(item, HubActionButton) and item.action == action
                ),
                None,
            )
            original_label = getattr(busy_button, "label", None)
            original_disabled = getattr(busy_button, "disabled", False)
            if busy_button is not None:
                busy_button.disabled = True
                busy_button.label = "Working…"

            age = self._interaction_age_seconds(interaction)
            if age is not None and age >= 1.0:
                logger.warning(
                    "Late Hub interaction dispatch action=%s guild=%s user=%s age=%.3fs",
                    action,
                    self.guild_id,
                    self.owner_id,
                    age,
                )
            ack_started = time.monotonic()
            try:
                if not interaction.response.is_done():
                    try:
                        await interaction.response.edit_message(view=self)
                    except discord.HTTPException as exc:
                        logger.warning(
                            "Hub interaction acknowledgement failed action=%s guild=%s user=%s error=%s",
                            action,
                            self.guild_id,
                            self.owner_id,
                            exc,
                        )
                        raise
                ack_elapsed = time.monotonic() - ack_started
                if ack_elapsed >= 1.0:
                    logger.warning(
                        "Slow Hub interaction acknowledgement action=%s guild=%s user=%s elapsed=%.3fs",
                        action,
                        self.guild_id,
                        self.owner_id,
                        ack_elapsed,
                    )
                await self.handle_action(interaction, action)
            finally:
                if busy_button is not None and busy_button in self.children:
                    busy_button.disabled = original_disabled
                    busy_button.label = original_label
                    if self.message is not None:
                        try:
                            await self.message.edit(view=self)
                        except discord.HTTPException:
                            pass

    def add_action(
        self,
        action: str,
        label: str,
        emoji: str,
        *,
        row: int,
        style: discord.ButtonStyle = discord.ButtonStyle.secondary,
        disabled: bool = False,
    ) -> None:
        self.add_item(
            HubActionButton(
                action=action,
                label=label,
                emoji=emoji,
                row=row,
                style=style,
                custom_id=hub_custom_id(self.guild_id, self.owner_id, "act", action),
                disabled=disabled,
            )
        )

    def rebuild(self, scope, profile: dict, world: dict) -> None:
        self.clear_items()
        self.add_item(HubPageSelect(self))

        now = time.time()
        plants = [
            plant
            for plant in profile.get("plants", []) or []
            if isinstance(plant, dict)
        ]
        ready_count = sum(
            1
            for plant in plants
            if plant_is_ready(profile, world, plant, now=now)
        )
        flower = _sum_mapping(profile.get("flower_stash"))
        queue = [
            item
            for item in profile.get("processing_queue", []) or []
            if isinstance(item, dict)
        ]
        completed_batches = sum(
            1
            for item in queue
            if now >= float(item.get("finish_time", now + 1))
        )
        crew_id = profile.get("crew_id")

        if self.page == "grow":
            selected_owned = (
                _positive_int(inv_get(profile, f"{self.selected_seed} seed"))
                if self.selected_seed
                else 0
            )
            free_slots = max(
                0,
                effective_pot_capacity(profile, scope) - len(plants),
            )
            selected_available = min(
                selected_owned,
                free_slots,
                MAX_PLANTS_PER_ACTION,
            )
            if self.selected_seed and selected_owned <= 0:
                self.selected_seed = None
                self.selected_plant_quantity = "1"

            self.add_item(HubSeedSelect(self, profile))
            self.add_item(HubPlantQuantitySelect(self, profile, scope))
            self.add_action(
                "plant",
                "Plant Selected",
                "🌱",
                row=3,
                style=discord.ButtonStyle.success,
                disabled=(
                    self.selected_seed is None
                    or selected_available <= 0
                ),
            )
            self.add_action(
                "harvest",
                "Harvest Ready",
                "✂️",
                row=3,
                style=discord.ButtonStyle.success,
                disabled=ready_count <= 0,
            )
            self.add_action("status", "Garden", "🪴", row=3)
            self.add_action("shop_seeds", "Seed Shop", "🛒", row=3)
            self.add_action("strains", "Strain Database", "🧬", row=3)
        elif self.page == "inventory":
            self.add_action("inventory", "Inventory", "🎒", row=1)
            self.add_action(
                "sell_all",
                "Sell All Flower",
                "💵",
                row=1,
                style=discord.ButtonStyle.success,
                disabled=flower <= 0,
            )
            self.add_action(
                "collect",
                "Collect Lab",
                "📦",
                row=1,
                disabled=completed_batches <= 0,
            )
            self.add_action("shop", "Shop", "🛒", row=1)
        elif self.page == "market":
            disabled = not scope.multiplayer
            self.add_action(
                "auction",
                "Browse Auctions",
                "🔨",
                row=1,
                disabled=disabled,
            )
            self.add_action(
                "bid_modal",
                "Place Bid",
                "💰",
                row=1,
                style=discord.ButtonStyle.primary,
                disabled=disabled,
            )
            self.add_action(
                "list_modal",
                "List Item",
                "📤",
                row=1,
                disabled=disabled,
            )
            self.add_action(
                "leaderboard",
                "Leaderboard",
                "🏆",
                row=1,
                disabled=disabled,
            )
            self.add_action(
                "market",
                "Strain Prices",
                "📊",
                row=1,
            )
        elif self.page == "lab":
            self.add_item(HubConcentrateSelect(self, profile))
            self.add_action(
                "process_modal",
                "Start Batch",
                "⚗️",
                row=2,
                style=discord.ButtonStyle.success,
                disabled=self.selected_concentrate is None,
            )
            self.add_action("lab", "Extraction Minigame", "🧪", row=2)
            self.add_action(
                "collect",
                "Collect Ready",
                "📦",
                row=2,
                disabled=completed_batches <= 0,
            )
            self.add_action(
                "sellconc_all",
                "Sell Concentrates",
                "💵",
                row=2,
                style=discord.ButtonStyle.success,
            )
            self.add_action("shop_equipment", "Equipment Shop", "🛒", row=2)
        elif self.page == "crime":
            self.add_item(
                HubStealTargetSelect(
                    self,
                    disabled=not scope.multiplayer,
                )
            )
            self.add_action(
                "heist_stealth",
                "Stealth Heist",
                "🥷",
                row=2,
                style=discord.ButtonStyle.success,
            )
            self.add_action(
                "heist_loud",
                "Loud Heist",
                "💥",
                row=2,
                style=discord.ButtonStyle.danger,
            )
            self.add_action("heist_con", "Con Job", "🎭", row=2)
            self.add_action(
                "steal_selected",
                "Rob Selected",
                "🔫",
                row=2,
                disabled=(
                    not scope.multiplayer
                    or self.selected_steal_target is None
                ),
            )
            self.add_action("launder_modal", "Launder Cash", "🧼", row=2)
            self.add_action("heat", "Heat", "🔥", row=3)
            self.add_action("heiststats", "Heist Stats", "📊", row=3)
            self.add_action("topheists", "Top Heists", "🏆", row=3)
        elif self.page == "progress":
            self.add_action(
                "daily",
                "Daily Reward",
                "☀️",
                row=1,
                style=discord.ButtonStyle.success,
            )
            self.add_action("quests", "Quests", "📜", row=1)
            self.add_action("achievements", "Achievements", "🏆", row=1)
            self.add_action("level", "Level & XP", "📈", row=1)
            self.add_action("prestige", "Prestige", "⭐", row=2)
            self.add_action("season", "Season", "🗓️", row=2)
            self.add_action("automation", "Grow Crew", "🤖", row=2)
        elif self.page == "social":
            if not scope.multiplayer:
                self.add_action("profile", "Profile", "👤", row=1)
                self.add_action("world-mode", "World Mode", "🌍", row=1)
            elif crew_id:
                self.add_action("crew_info", "Crew Info", "👥", row=1)
                self.add_action("crew_deposit_modal", "Deposit", "🏦", row=1)
                self.add_action("crew_withdraw_modal", "Withdraw", "💸", row=2)
                self.add_action(
                    "crew_leave",
                    "Leave Crew",
                    "🚪",
                    row=1,
                    style=discord.ButtonStyle.danger,
                )
                self.add_action("crew_war", "Turf War", "⚔️", row=1)
                self.add_action("district", "District", "🏙️", row=1)
                self.add_action("profile", "Profile", "👤", row=2)
                self.add_action("leaderboard", "Leaderboard", "🏆", row=2)
            else:
                self.add_action(
                    "crew_create_modal",
                    "Create Crew",
                    "➕",
                    row=1,
                    style=discord.ButtonStyle.success,
                )
                self.add_action("crew_join_modal", "Join Crew", "👥", row=1)
                self.add_action("profile", "Profile", "👤", row=1)
                self.add_action("leaderboard", "Leaderboard", "🏆", row=1)
                self.add_action("district", "District", "🏙️", row=1)
            self.add_action("sesh", "Start Sesh", "🍻", row=3)
            self.add_action("movie", "Movie Night", "🎬", row=3)
            self.add_action("karaoke", "Karaoke", "🎤", row=3)
            self.add_action(
                "chat_modal",
                "Ask the Plug",
                "💬",
                row=3,
                style=discord.ButtonStyle.primary,
            )
        elif self.page == "casino":
            self.add_item(HubCasinoGameSelect(self))
            self.add_action(
                "casino_play",
                "Play Selected",
                "🎲",
                row=2,
                style=discord.ButtonStyle.success,
                disabled=self.selected_casino_game is None,
            )
            self.add_action("casino", "Casino Profile", "🎰", row=2)
            self.add_action("casinolb", "Casino Rankings", "🏆", row=2)
        elif self.page == "settings":
            self.add_action("notifications", "Notifications", "📟", row=1)
            self.add_action("world-mode", "World Mode", "🌍", row=1)
            self.add_action("setup", "Server Setup", "🛠️", row=1)
            self.add_action("profile-settings", "Profile & Privacy", "🪪", row=1)
            self.add_action("help", "Help", "❓", row=1)
        else:
            self.add_action(
                "next_move",
                "Take Me There",
                "🧭",
                row=1,
                style=discord.ButtonStyle.success,
            )
            self.add_action(
                "shop",
                "Shop",
                "🛒",
                row=2,
                style=discord.ButtonStyle.primary,
            )
            self.add_action(
                "harvest",
                "Harvest",
                "✂️",
                row=2,
                style=discord.ButtonStyle.success,
                disabled=ready_count <= 0,
            )
            self.add_action(
                "daily",
                "Daily",
                "☀️",
                row=2,
                style=discord.ButtonStyle.success,
            )
            self.add_action("profile", "Profile", "👤", row=2)
            self.add_action("inventory", "Inventory", "🎒", row=2)

        self.add_action("refresh", "Refresh", "🔄", row=4)
        self.add_action(
            "close",
            "Close",
            "✖️",
            row=4,
            style=discord.ButtonStyle.danger,
        )

    async def refresh(self, interaction: discord.Interaction) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer()
        await self.refresh_original(interaction)

    async def refresh_original(self, interaction: discord.Interaction) -> None:
        scope, profile, world = await self.state()
        self.rebuild(scope, profile, world)

        # The Hub owns the InteractionMessage returned by the original ephemeral
        # slash response. Component interactions also expose interaction.message,
        # but discord.py treats that as a normal channel Message; editing it uses
        # the channel-message endpoint and Discord returns 10008 for ephemerals.
        message = self.message
        if message is None:
            # A view rehydrated by the persistent dispatch path (finding B1)
            # never saw the original response; fetch it through this press's
            # own interaction so the edit still uses the webhook endpoint.
            original_response = getattr(interaction, "original_response", None)
            if asyncio.iscoroutinefunction(original_response):
                try:
                    message = await original_response()
                except discord.HTTPException:
                    message = None
            if message is not None:
                self.message = message
        if message is None:
            message = interaction.message
        if message is not None:
            edited = await message.edit(
                embed=self.cog.build_embed(
                    scope,
                    profile,
                    world,
                    page=self.page,
                    selected_seed=self.selected_seed,
                    selected_plant_quantity=self.selected_plant_quantity,
                ),
                view=self,
            )
            if edited is not None:
                self.message = edited

    async def open_shop(
        self,
        interaction: discord.Interaction,
        *,
        category: str = "all",
    ) -> None:
        economy = self.cog.bot.get_cog("Economy")
        if economy is None:
            if interaction.response.is_done():
                await interaction.followup.send(
                    "⚠️ Shop is temporarily unavailable.",
                    ephemeral=True,
                )
                return
            return await interaction.response.send_message(
                "⚠️ Shop is temporarily unavailable.",
                ephemeral=True,
            )

        response_owned = not interaction.response.is_done()
        if response_owned:
            await interaction.response.defer(ephemeral=True, thinking=True)

        scope, profile = await economy._profile_for(self.guild_id, self.owner_id)
        view = ShopView(
            economy,
            self.owner_id,
            self.guild_id,
            category=category,
        )
        view.rebuild(profile)
        embed = economy.build_shop_embed(
            scope,
            profile,
            category=category,
        )
        if response_owned:
            view.message = await interaction.edit_original_response(
                embed=embed,
                view=view,
            )
        else:
            view.message = await interaction.followup.send(
                embed=embed,
                view=view,
                ephemeral=True,
                wait=True,
            )

    async def open_notifications(self, interaction: discord.Interaction) -> None:
        notifications = self.cog.bot.get_cog("NotificationPreferencesCog")
        if notifications is None:
            if interaction.response.is_done():
                await interaction.followup.send(
                    "⚠️ Notification settings are temporarily unavailable.",
                    ephemeral=True,
                )
                return
            return await interaction.response.send_message(
                "⚠️ Notification settings are temporarily unavailable.",
                ephemeral=True,
            )

        response_owned = not interaction.response.is_done()
        if response_owned:
            await interaction.response.defer(ephemeral=True, thinking=True)

        scope, preferences = await notifications.get_state(
            self.guild_id,
            self.owner_id,
        )
        view = NotificationPreferencesView(
            notifications,
            self.owner_id,
            self.guild_id,
        )
        embed = notifications.build_panel(scope, preferences)
        if response_owned:
            view.message = await interaction.edit_original_response(
                embed=embed,
                view=view,
            )
        else:
            view.message = await interaction.followup.send(
                embed=embed,
                view=view,
                ephemeral=True,
                wait=True,
            )

    async def _run_panel_action(
        self,
        interaction: discord.Interaction,
        command_name: str,
        action,
        **kwargs,
    ) -> None:
        """Dispatch a registry panel action: no framework involved.

        Mirrors run_command's player-facing behavior exactly — the
        same availability denial, the same defer, the same cooldown
        and refusal messages — with the action's declared rules
        (guild-only, permission, custom check, own cooldown guard)
        enforced here instead of by command decorators.

        Money commands (HUB_LOCKED_PANEL_COMMANDS) also hold the hub's
        action lock for their whole run, whichever surface reached
        them: button dispatch already holds it for this task (detected
        via the lock owner, never re-acquired), while modal submits —
        which bypass interaction_check entirely — acquire it here or
        are rejected visibly when another action holds it (finding D3).

        Every run first claims its interaction id with the cog (finding
        D19): a re-delivered press (gateway resume, client retry) is
        acknowledged without re-executing. Navigation, selects and
        refresh never pass through here, so they are never deduped.
        """
        interaction_id = getattr(interaction, "id", None)
        claim = getattr(self.cog, "claim_interaction", None)
        if (
            callable(claim)
            and isinstance(interaction_id, int)
            and not isinstance(interaction_id, bool)
            and not claim(interaction_id)
        ):
            return await self._reject_replayed_action(interaction)
        if (
            command_name in HUB_LOCKED_PANEL_COMMANDS
            and self._action_lock_owner is not asyncio.current_task()
        ):
            # Acknowledge BEFORE the lock check/wait. The body's defer
            # used to be the first response, and it sits inside the lock
            # hold: a submit that had to wait for the lock (a competing
            # action taking it between the check and the hold, or a slow
            # previous action) sat unacknowledged until Discord killed
            # the interaction at ~3s — the player got "Something went
            # wrong. Try again." with the modal left open, and the bot
            # logged nothing because the submit was only parked, never
            # raised. Deferring first makes the wait safe, and the
            # duplicate/replay rejections answer through the followup
            # when the response is already done, so their behavior is
            # unchanged. (Live Play Cups failure, 2026-12-15.)
            if self.cog.bot.get_cog(action.cog_name) is None:
                # Unavailable actions are denied by the body without an
                # acknowledgement, exactly as before this ordering change.
                return await self._run_panel_action_body(
                    interaction, command_name, action, **kwargs
                )
            if not interaction.response.is_done():
                await interaction.response.defer(ephemeral=True, thinking=True)
            if self._action_lock.locked():
                return await self._reject_duplicate_action(interaction)
            wait_started = time.monotonic()
            async with self._hold_action_lock():
                waited = time.monotonic() - wait_started
                if waited >= 0.5:
                    logger.warning(
                        "Panel action waited %.3fs for the action lock "
                        "after acknowledging command=%s guild=%s user=%s",
                        waited,
                        command_name,
                        self.guild_id,
                        self.owner_id,
                    )
                return await self._run_panel_action_body(
                    interaction, command_name, action, **kwargs
                )
        return await self._run_panel_action_body(
            interaction, command_name, action, **kwargs
        )

    async def _run_panel_action_body(
        self,
        interaction: discord.Interaction,
        command_name: str,
        action,
        **kwargs,
    ) -> None:
        cog = self.cog.bot.get_cog(action.cog_name)
        if cog is None:
            denial = f"⚠️ /{command_name} is temporarily unavailable."
            if interaction.response.is_done():
                return await interaction.followup.send(denial, ephemeral=True)
            return await interaction.response.send_message(denial, ephemeral=True)
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True, thinking=True)
        ctx = GameResponder(self.cog.bot, interaction)
        try:
            if action.guild_only and interaction.guild is None:
                raise ActionDenied("guild only")
            if action.permission is not None:
                permissions = getattr(interaction.user, "guild_permissions", None)
                if permissions is None or not getattr(
                    permissions, action.permission, False
                ):
                    raise ActionDenied("missing permission")
            if action.check is not None and not action.check(ctx):
                raise ActionDenied("check failed")
            if action.cooldown is not None:
                bucket_ids = {
                    "user_id": interaction.user.id,
                    "guild_id": interaction.guild.id if interaction.guild else None,
                    "channel_id": (
                        interaction.channel.id if interaction.channel else None
                    ),
                }
                GUARD.acquire(action.name, action.cooldown, **bucket_ids)
                ctx._panel_reset = lambda: GUARD.reset(
                    action.name, action.cooldown, **bucket_ids
                )
            await action.handler(cog, ctx, **kwargs)
        except ActionOnCooldown as exc:
            await interaction.followup.send(
                f"⏳ Try again in **{exc.retry_after:.1f}s**.",
                ephemeral=True,
            )
            return
        except ActionDenied:
            await interaction.followup.send(
                "❌ You cannot use that action here.",
                ephemeral=True,
            )
            return
        except Exception as exc:
            return await report_player_ui_error(
                self.cog.bot,
                interaction,
                exc,
                SimpleNamespace(label=f"/{command_name}"),
                surface="Game Hub action",
            )
        await self.refresh_original(interaction)

    async def run_command(
        self,
        interaction: discord.Interaction,
        command_name: str,
        **kwargs,
    ) -> None:
        """Dispatch a panel action by name.

        The allow-list is the panel's public surface; the registry is
        its implementation. An allow-listed name with no registration
        is a conversion bug, surfaced to the player as temporary
        unavailability (and made impossible by the registry contract
        test, which requires the two sets to be equal).
        """
        denial = None
        if command_name not in SAFE_HUB_COMMANDS:
            denial = "❌ That action is not available from the game panel."
        elif command_name not in PANEL_ACTIONS:
            denial = f"⚠️ /{command_name} is temporarily unavailable."
        if denial is not None:
            if interaction.response.is_done():
                return await interaction.followup.send(denial, ephemeral=True)
            return await interaction.response.send_message(denial, ephemeral=True)
        return await self._run_panel_action(
            interaction, command_name, PANEL_ACTIONS[command_name], **kwargs
        )

    # Where each recommendation is acted on. The next-move button takes
    # the player to this page; it never performs the action itself, so
    # playing the game can't collapse into pressing one button — the
    # player still makes the sale, harvest, and claim in context, where
    # the prices, amounts, and choices are visible.
    NEXT_MOVE_DESTINATIONS = {
        "sell": "inventory",
        "harvest": "grow",
        "status": "grow",
        "plant": "grow",
        "collect": "lab",
        "daily": "progress",
    }

    async def perform_next_move(self, interaction: discord.Interaction) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer()
        scope, profile, world = await self.state()
        step = choose_onboarding_step(scope, profile, world, now=time.time())

        if step.key == "world_mode":
            return await self.run_command(interaction, "world-mode")
        if step.key == "buy_seed":
            return await self.open_shop(interaction, category="seeds")
        if step.key == "plant":
            marker = "strain_name:"
            if marker in step.command:
                self.selected_seed = step.command.split(marker, 1)[1].strip()
                self.selected_plant_quantity = "1"
        self.page = self.NEXT_MOVE_DESTINATIONS.get(step.key, "home")
        return await self.refresh(interaction)

    async def handle_action(self, interaction: discord.Interaction, action: str) -> None:
        if action == "refresh":
            return await self.refresh(interaction)
        if action == "close":
            if not interaction.response.is_done():
                await interaction.response.defer()
            try:
                if self.message is not None:
                    await self.message.delete()
                else:
                    await interaction.delete_original_response()
            except discord.NotFound:
                pass
            self.stop()
            return
        if action == "shop":
            return await self.open_shop(interaction)
        if action == "shop_seeds":
            return await self.open_shop(interaction, category="seeds")
        if action == "shop_equipment":
            return await self.open_shop(interaction, category="equipment")
        if action == "next_move":
            return await self.perform_next_move(interaction)
        if action == "casino_play":
            if not self.selected_casino_game:
                return await interaction.response.send_message(
                    "🎰 Choose a casino game first.",
                    ephemeral=True,
                )
            return await interaction.response.send_modal(
                HubCasinoBetModal(self, self.selected_casino_game)
            )
        if action == "process_modal":
            if not self.selected_concentrate:
                return await interaction.response.send_message(
                    "⚗️ Choose a concentrate first.",
                    ephemeral=True,
                )
            return await interaction.response.send_modal(
                HubProcessModal(self, self.selected_concentrate)
            )
        if action == "crew_create_modal":
            return await interaction.response.send_modal(HubCrewCreateModal(self))
        if action == "crew_join_modal":
            return await interaction.response.send_modal(HubCrewJoinModal(self))
        if action == "crew_deposit_modal":
            return await interaction.response.send_modal(HubCrewDepositModal(self))
        if action == "crew_withdraw_modal":
            return await interaction.response.send_modal(HubCrewWithdrawModal(self))
        if action == "steal_selected":
            if self.selected_steal_target is None:
                return await interaction.response.send_message(
                    "🔫 Choose a player first.",
                    ephemeral=True,
                )
            return await self.run_command(
                interaction,
                "steal",
                target=self.selected_steal_target,
            )
        if action == "bid_modal":
            return await interaction.response.send_modal(HubBidModal(self))
        if action == "list_modal":
            return await interaction.response.send_modal(HubAuctionListModal(self))
        if action == "launder_modal":
            return await interaction.response.send_modal(HubLaunderModal(self))
        if action == "heist_stealth":
            return await self.run_command(interaction, "heist", mode="solo", arg="stealth")
        if action == "heist_loud":
            return await self.run_command(interaction, "heist", mode="solo", arg="loud")
        if action == "heist_con":
            return await self.run_command(interaction, "heist", mode="solo", arg="con")
        if action == "notifications":
            return await self.open_notifications(interaction)
        if action == "plant":
            if not self.selected_seed:
                return await interaction.response.send_message(
                    "🌱 Choose one of your owned seeds first.",
                    ephemeral=True,
                )
            return await self.run_command(
                interaction,
                "plant",
                count=max(1, _positive_int(self.selected_plant_quantity)),
                strain_name=self.selected_seed,
            )
        if action == "sell_all":
            return await self.run_command(
                interaction,
                "sell",
                amount="all",
                strain_name=None,
            )
        if action == "sellconc_all":
            return await self.run_command(interaction, "sellconc", amount="all")
        if action == "automation":
            # Defer first: the state load below is a database round-trip
            # and must not sit inside the interaction response window.
            if not interaction.response.is_done():
                await interaction.response.defer(ephemeral=True, thinking=True)
            _scope, profile, _world = await self.state()
            settings = profile.get("settings")
            enabled = not (
                isinstance(settings, dict)
                and settings.get("automation_enabled") is False
            )
            return await self.run_command(
                interaction, "automation", mode="off" if enabled else "on"
            )
        if action == "chat_modal":
            return await interaction.response.send_modal(HubChatModal(self))
        if action == "lab":
            # The lab page's minigame button: play the extraction
            # minigame for the concentrate the player picked above
            # (Shatter when they have not picked one — the handler's
            # own default). Before this, the button fell through to
            # the generic dispatch with no arguments at all, so a
            # button labeled "Lab Status" silently started a Shatter
            # run and ignored the concentrate picker entirely.
            return await self.run_command(
                interaction,
                "lab",
                conc_type=self.selected_concentrate or "shatter",
                amount=10,
            )

        command_name = {
            "harvest": "harvest",
            "status": "status",
            "inventory": "inventory",
            "collect": "collect",
            "lab": "lab",
            "process": "process",
            "auction": "auction",
            "heat": "heat",
            "heiststats": "heiststats",
            "topheists": "topheists",
            "daily": "growdaily",
            "prestige": "prestige",
            "season": "season",
            "market": "market",
            "quests": "growquests",
            "achievements": "growachievements",
            "level": "growlevel",
            "profile": "profile",
            "crew": "crew",
            "crew_info": "crew info",
            "crew_leave": "crew leave",
            "crew_war": "crew war",
            "district": "district",
            "leaderboard": "leaderboard",
            "casino": "casino",
            "casinolb": "casinolb",
            "world-mode": "world-mode",
            "profile-settings": "profile-settings",
            "help": "help",
            "strains": "strains",
            "setup": "setup",
            "sesh": "sesh",
            "movie": "movie",
            "karaoke": "karaoke",
        }.get(action)
        if command_name is None:
            return await interaction.response.send_message(
                "⚠️ That game-panel action is not configured.",
                ephemeral=True,
            )
        await self.run_command(interaction, command_name)

    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
        item: discord.ui.Item,
    ) -> None:
        await report_player_ui_error(
            self.cog.bot,
            interaction,
            error,
            item,
            surface="Game Hub",
        )

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
        self.stop()


WELCOME_BACK_MIN_AWAY_SECONDS = 3600.0


def _format_away(seconds: float) -> str:
    total_minutes = max(1, int(seconds // 60))
    days, remainder = divmod(total_minutes, 24 * 60)
    hours, minutes = divmod(remainder, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def _welcome_back_summary(profile: dict, world: dict, *, now: float, away_seconds: float) -> str | None:
    """What finished while the player was away, or None when nothing did."""
    ready_plants = sum(
        1
        for plant in profile.get("plants", []) or []
        if isinstance(plant, dict) and plant_is_ready(profile, world, plant, now=now)
    )
    finished_batches = sum(
        1
        for item in profile.get("processing_queue", []) or []
        if isinstance(item, dict) and now >= float(item.get("finish_time", now + 1))
    )
    parts = []
    if ready_plants:
        parts.append(f"🌱 **{ready_plants} plant(s)** ready to harvest")
    if finished_batches:
        parts.append(f"⚗️ **{finished_batches} lab batch(es)** finished processing")
    if not daily_claimed_today(profile):
        parts.append("☀️ Your **daily reward** is ready to claim")
    if not parts:
        return None
    board = market_board(world)
    if board:
        hot_name, hot_mult = board[0]
        cold_name, cold_mult = board[-1]
        if hot_mult >= 1.30 and hot_mult - 1.0 >= 1.0 - cold_mult:
            display = GROWTH_CYCLES.get(hot_name, {}).get("display_name", hot_name.title())
            parts.append(
                f"📈 **{display}** is trading hot at **{int(hot_mult * 100)}%** — check `/market` before you sell"
            )
        elif cold_mult <= 0.70:
            display = GROWTH_CYCLES.get(cold_name, {}).get("display_name", cold_name.title())
            parts.append(
                f"📉 **{display}** crashed to **{int(cold_mult * 100)}%** — worth holding off selling it"
            )
    return f"You were away for **{_format_away(away_seconds)}**.\n" + "\n".join(parts)


# Panel locks idle longer than this are swept: panel views time out at
# 600s, and an unlocked idle lock carries no state — panel_lock()
# recreates it on demand. Matches the record cache's idle TTL.
PANEL_LOCK_IDLE_SECONDS = 900.0
PANEL_LOCK_SWEEP_INTERVAL_SECONDS = 60.0

# Press-replay dedupe window (finding D19): Discord can re-deliver a
# component interaction (gateway resume, client retry), and a replayed
# mutating press would otherwise execute twice. Re-deliveries arrive
# within seconds of the original, so a short in-memory window is
# enough; nothing is persisted and the registry is size-capped.
INTERACTION_DEDUPE_WINDOW_SECONDS = 120.0
INTERACTION_DEDUPE_MAX_ENTRIES = 512


class GameHub(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._panel_locks: dict[tuple[int, int], asyncio.Lock] = {}
        self._panel_lock_seen: dict[tuple[int, int], float] = {}
        self._panel_lock_swept_at = 0.0
        self._claimed_interactions: dict[int, float] = {}

    def claim_interaction(
        self, interaction_id: int, *, now: float | None = None
    ) -> bool:
        """Claim an interaction id for execution; False if it is a replay.

        The first delivery of an id inside the dedupe window returns
        True and is recorded; any re-delivery returns False. Expired
        entries are dropped on each claim and the registry is capped at
        INTERACTION_DEDUPE_MAX_ENTRIES, oldest first, so it stays
        bounded under a replay flood.
        """
        moment = time.monotonic() if now is None else now
        cutoff = moment - INTERACTION_DEDUPE_WINDOW_SECONDS
        for stale in [
            key for key, seen in self._claimed_interactions.items() if seen < cutoff
        ]:
            del self._claimed_interactions[stale]
        key = int(interaction_id)
        if key in self._claimed_interactions:
            return False
        self._claimed_interactions[key] = moment
        while len(self._claimed_interactions) > INTERACTION_DEDUPE_MAX_ENTRIES:
            oldest = min(
                self._claimed_interactions,
                key=self._claimed_interactions.get,
            )
            del self._claimed_interactions[oldest]
        return True

    def panel_lock(self, guild_id: int, owner_id: int) -> asyncio.Lock:
        """The single-flight action lock for one player's panel.

        Keyed by (guild, owner) rather than held by one view instance, so
        a view rehydrated after a restart (finding B1) shares the lock
        with any live view for the same panel.
        """
        key = (int(guild_id), int(owner_id))
        now = time.monotonic()
        self._panel_lock_seen[key] = now
        if now - self._panel_lock_swept_at >= PANEL_LOCK_SWEEP_INTERVAL_SECONDS:
            self._panel_lock_swept_at = now
            self.sweep_idle_panel_locks(now=now)
        lock = self._panel_locks.get(key)
        if lock is None:
            lock = self._panel_locks[key] = asyncio.Lock()
        return lock

    def sweep_idle_panel_locks(
        self,
        *,
        now: float | None = None,
        max_idle_seconds: float = PANEL_LOCK_IDLE_SECONDS,
    ) -> tuple[tuple[int, int], ...]:
        """Drop panel locks idle past the TTL (audit finding D11).

        Held locks are never dropped. An evicted lock is recreated by
        the next panel_lock() call for that panel, so eviction is safe
        for panels that come back later.
        """
        moment = time.monotonic() if now is None else now
        evicted: list[tuple[int, int]] = []
        for key, lock in list(self._panel_locks.items()):
            if lock.locked():
                continue
            if moment - self._panel_lock_seen.get(key, 0.0) <= max_idle_seconds:
                continue
            del self._panel_locks[key]
            self._panel_lock_seen.pop(key, None)
            evicted.append(key)
        return tuple(evicted)

    async def cog_check(self, ctx) -> bool:
        try:
            require_guild_id(ctx)
        except GuildContextRequired as exc:
            await ctx.send(f"❌ {exc}.")
            return False
        return True

    async def state(self, guild_id: int, user_id: int):
        scope = await resolve_game_scope(self.bot.db, int(guild_id), int(user_id))
        profile = await self.bot.db.get_profile(scope.scope_id, int(user_id))
        world = await self.bot.db.get_world(scope.scope_id)
        return scope, profile, world

    async def _welcome_back(self, scope, profile: dict, world: dict, user_id: int) -> str | None:
        """Summarize what finished while the player was away; stamp the visit.

        ``last_login`` tracks the last time the player opened the game
        panel. Opening it after an hour or more away surfaces a summary
        of everything that finished in the meantime (the idle-game
        welcome-back moment); every open re-stamps the visit.
        """
        now = time.time()
        raw_last_login = profile.get("last_login")
        last_login = float(raw_last_login) if isinstance(raw_last_login, (int, float)) else 0.0
        # A corrupt/future last_login would make `away` negative, and a
        # negative away also fails the re-stamp condition below, so the
        # bad value would persist forever (finding D13). Clamp the away
        # time at 0 and always re-stamp a future stamp back to now.
        away = max(0.0, now - last_login) if last_login > 0 else 0.0
        summary = (
            _welcome_back_summary(profile, world, now=now, away_seconds=away)
            if away >= WELCOME_BACK_MIN_AWAY_SECONDS
            else None
        )
        if away >= 60 or last_login <= 0 or last_login > now:
            async with self.bot.db.scope_lock(scope.scope_id):
                profile["last_login"] = now
                self.bot.db.mark_profile_dirty(scope.scope_id, int(user_id))
        return summary

    def build_embed(
        self,
        scope,
        profile: dict,
        world: dict,
        *,
        page: str = "home",
        selected_seed: str | None = None,
        selected_plant_quantity: str = "1",
    ) -> discord.Embed:
        now = time.time()
        plants = [
            plant
            for plant in profile.get("plants", []) or []
            if isinstance(plant, dict)
        ]
        ready_count = sum(
            1
            for plant in plants
            if plant_is_ready(profile, world, plant, now=now)
        )
        wallet = _positive_int(profile.get("grams"))
        dirty_cash = _positive_int(profile.get("dirty_cash"))
        level = max(1, _positive_int(profile.get("level")) or 1)
        xp = _positive_int(profile.get("xp"))
        needed = max(1, int(xp_needed_for_level(level)))
        flower = _sum_mapping(profile.get("flower_stash"))
        concentrates = _sum_mapping(profile.get("concentrates"))

        embed = discord.Embed(
            title={
                "home": "🌿 Idle Grow Command Center",
                "grow": "🌱 Grow Room",
                "inventory": "🎒 Inventory & Sales",
                "market": "🔨 Market & Auctions",
                "lab": "⚗️ Concentrate Lab",
                "crime": "🕶️ Crime",
                "progress": "📈 Progression",
                "social": "👥 Social & World",
                "casino": "🎰 Casino",
                "settings": "⚙️ Player Settings",
            }.get(page, "🌿 Idle Grow Command Center"),
            color=discord.Color.green(),
        )
        embed.description = (
            f"**Active save:** {scope.emoji} {scope.label}\n"
            f"💵 **Cash:** {_cash(wallet)} • ⭐ **Lv {level}** • "
            f"🌿 **{len(plants)} plants ({ready_count} ready)**"
        )

        if page == "grow":
            lines = []
            for index, plant in enumerate(plants[:10], start=1):
                strain = str(plant.get("strain", "unknown")).title()
                status = (
                    "✅ READY"
                    if plant_is_ready(profile, world, plant, now=now)
                    else f"<t:{int(plant_ready_at(profile, world, plant))}:R>"
                )
                lines.append(f"**{index}. {strain}** • {status}")
            embed.add_field(
                name="Your Garden",
                value="\n".join(lines)
                or "No plants growing. Buy a seed, choose it below, and plant.",
                inline=False,
            )
            embed.add_field(
                name="Next Plant",
                value=(
                    (
                        f"Selected seed: **{selected_seed.title()}**\n"
                        f"Bulk quantity: **×{max(1, _positive_int(selected_plant_quantity))}**"
                    )
                    if selected_seed
                    else "Choose one of your owned seeds below."
                ),
                inline=False,
            )
        elif page == "inventory":
            items = profile.get("items")
            items = items if isinstance(items, dict) else {}
            item_types = sum(1 for amount in items.values() if _positive_int(amount) > 0)
            embed.add_field(
                name="Stash",
                value=(
                    f"🎒 **{item_types} item types**\n"
                    f"🌿 **{flower:,}g flower**\n"
                    f"⚗️ **{concentrates:,}g concentrates**\n"
                    f"🧼 **{_cash(dirty_cash)} dirty cash**"
                ),
                inline=False,
            )
            embed.add_field(
                name="Quick Actions",
                value="Inspect inventory, sell all flower, collect finished lab work, or open the shop.",
                inline=False,
            )
        elif page == "market":
            auctions = world.get("auctions")
            auctions = auctions if isinstance(auctions, dict) else {}
            lines = []
            for auction_id, auction in list(auctions.items())[:5]:
                if not isinstance(auction, dict):
                    continue
                lines.append(
                    f"**{auction_id}** • {str(auction.get('item_name', 'item')).title()} • "
                    f"{_cash(auction.get('current_bid', 0))}"
                )
            board = market_board(world)
            hot = ", ".join(
                f"**{GROWTH_CYCLES.get(name, {}).get('display_name', name.title())}** {int(mult * 100)}%"
                for name, mult in board[:3]
            )
            cold = ", ".join(
                f"**{GROWTH_CYCLES.get(name, {}).get('display_name', name.title())}** {int(mult * 100)}%"
                for name, mult in board[-2:]
            )
            embed.add_field(
                name="Strain Prices",
                value=f"📈 Hot: {hot}\n📉 Cold: {cold}\nFull board: `/market`",
                inline=False,
            )
            embed.add_field(
                name="Auction House",
                value="\n".join(lines) or "No active auctions.",
                inline=False,
            )
            embed.add_field(
                name="Controls",
                value="Browse full listings, place a bid, or list an inventory item without typing command arguments.",
                inline=False,
            )
        elif page == "lab":
            queue = [
                item
                for item in profile.get("processing_queue", []) or []
                if isinstance(item, dict)
            ]
            completed = sum(
                1
                for item in queue
                if now >= float(item.get("finish_time", now + 1))
            )
            embed.add_field(
                name="Extraction Queue",
                value=(
                    f"⚗️ **{len(queue)} active batch(es)** • "
                    f"📦 **{completed} ready to collect**\n"
                    f"🌿 Flower available: **{flower:,}g**"
                ),
                inline=False,
            )
            embed.add_field(
                name="How it works",
                value="Choose a concentrate below, tap Start Batch, enter the amount, and collect it here when finished.",
                inline=False,
            )
        elif page == "crime":
            stats = profile.get("stats")
            stats = stats if isinstance(stats, dict) else {}
            embed.add_field(name="Heat", value=f"**{_positive_int(profile.get('heat'))}%**", inline=True)
            embed.add_field(name="Dirty Cash", value=_cash(dirty_cash), inline=True)
            embed.add_field(
                name="Record",
                value=(
                    f"Heists won: **{_positive_int(stats.get('heists_won'))}**\n"
                    f"Robberies: **{_positive_int(stats.get('steals'))}**"
                ),
                inline=True,
            )
            embed.add_field(
                name="Jobs",
                value="Choose a solo plan directly. In multiplayer saves, pick a player above and tap Rob Selected. Launder opens a private amount form.",
                inline=False,
            )
        elif page == "progress":
            quests = [
                quest
                for quest in profile.get("daily_quests", []) or []
                if isinstance(quest, dict)
            ]
            completed = sum(1 for quest in quests if quest.get("completed"))
            achievements = len(profile.get("achievements", []) or [])
            embed.add_field(name="Level", value=f"**{level}** • **{xp:,}/{needed:,} XP**", inline=True)
            embed.add_field(name="Daily Quests", value=f"**{completed}/{len(quests)} completed**", inline=True)
            embed.add_field(name="Achievements", value=f"**{achievements} unlocked**", inline=True)
            prestige_now = prestige_level(profile)
            prestige_bonus = int(round((prestige_multiplier(profile) - 1) * 100))
            embed.add_field(
                name="Prestige",
                value=(
                    f"**{prestige_now}** • **+{prestige_bonus}%** sell & lab value"
                    if prestige_now > 0
                    else f"**0** • Reach level {PRESTIGE_REQUIRED_LEVEL} to prestige for permanent bonuses"
                ),
                inline=True,
            )
        elif page == "social":
            crew_name = "None"
            crew_id = profile.get("crew_id")
            crews = world.get("crews")
            if crew_id and isinstance(crews, dict):
                crew = crews.get(str(crew_id))
                if isinstance(crew, dict):
                    crew_name = str(crew.get("name") or "Unknown")
            district = world.get("district")
            district_owner = "None"
            if isinstance(district, dict) and district.get("owner_crew_id"):
                district_owner = str(district.get("owner_name") or "Unknown")
            embed.add_field(name="Crew", value=crew_name, inline=True)
            embed.add_field(name="District Owner", value=district_owner, inline=True)
            embed.add_field(
                name="Multiplayer",
                value="Enabled" if scope.multiplayer else "Unavailable in this save",
                inline=True,
            )
            embed.add_field(
                name="Controls",
                value=(
                    "Manage your crew, district, profile, and leaderboard directly below."
                    if scope.multiplayer
                    else "This save is private. Open World Mode below if you want multiplayer systems."
                ),
                inline=False,
            )
        elif page == "casino":
            stats = profile.get("stats")
            stats = stats if isinstance(stats, dict) else {}
            embed.add_field(name="Bankroll", value=_cash(wallet), inline=True)
            embed.add_field(
                name="Tracked Profit",
                value=_cash(stats.get("casino_total_profit", 0)),
                inline=True,
            )
            embed.add_field(
                name="Play",
                value=(
                    "Choose a game below, tap **Play Selected**, then enter the wager and "
                    "game-specific choice in the private form. No wager is placed until you submit it."
                ),
                inline=False,
            )
        elif page == "settings":
            settings = profile.get("settings")
            settings = settings if isinstance(settings, dict) else {}
            privacy = profile.get("profile_signature_privacy")
            privacy = privacy if isinstance(privacy, dict) else {}
            embed.add_field(
                name="Ready-work Alerts",
                value="Enabled" if settings.get("notifications", True) is not False else "Disabled",
                inline=True,
            )
            embed.add_field(
                name="Profile Signature",
                value="Disabled" if privacy.get("signature_disabled") else "Enabled",
                inline=True,
            )
            embed.add_field(name="Save", value=f"{scope.emoji} {scope.label}", inline=True)
            embed.add_field(
                name="Panels",
                value="Notifications, World Mode, and Profile & Privacy open their full interactive controls.",
                inline=False,
            )
        else:
            step = choose_onboarding_step(scope, profile, world, now=now)
            embed.add_field(
                name=f"{step.emoji} Recommended Next Move",
                value=f"**{step.title}**\n{step.reason}",
                inline=False,
            )
            embed.add_field(
                name="Operation",
                value=(
                    f"🌦️ **Weather:** {str(world.get('weather') or 'Normal')}\n"
                    f"🌿 **Flower:** {flower:,}g • ⚗️ **Concentrates:** {concentrates:,}g\n"
                    f"🧼 **Dirty cash:** {_cash(dirty_cash)}"
                ),
                inline=False,
            )
            embed.add_field(
                name="Play from this panel",
                value="Use the section menu and buttons below — this panel is the whole game. `/idle` is the only command there is.",
                inline=False,
            )

        embed.set_footer(
            text="Private player panel • refresh anytime • expires after 10 minutes"
        )
        return embed

    async def send_hub_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            return await interaction.response.send_message(
                "❌ The game menu can only be used inside a server.",
                ephemeral=True,
            )

        # A button interaction has the same short acknowledgement window as a slash
        # command. A cold scope/profile/world load must never consume that window.
        await interaction.response.defer(ephemeral=True, thinking=True)
        scope, profile, world = await self.state(
            interaction.guild_id,
            interaction.user.id,
        )
        welcome = await self._welcome_back(scope, profile, world, interaction.user.id)
        view = GameHubView(self, interaction.user.id, interaction.guild_id)
        view.rebuild(scope, profile, world)
        embed = self.build_embed(scope, profile, world)
        if welcome is not None:
            embed.insert_field_at(0, name="🌿 While You Were Away", value=welcome, inline=False)
        view.message = await interaction.edit_original_response(
            embed=embed,
            view=view,
        )

    async def _send_hub_from_context(self, ctx) -> None:
        guild_id = require_guild_id(ctx)
        interaction = ctx.interaction
        if interaction is None:
            # Prefix invocations reach here only for the owner (main.py
            # gates typed commands), but the hub is a private player
            # panel: posting it publicly lets anyone watch it and every
            # press by others earns a scold (audit C6). Point at the
            # slash command instead of posting a public panel.
            await ctx.send(
                "🎮 The game panel is private — use the `/idle` slash command to open yours."
            )
            return
        await ctx.defer(ephemeral=True)

        scope, profile, world = await self.state(guild_id, ctx.author.id)
        welcome = await self._welcome_back(scope, profile, world, ctx.author.id)
        view = GameHubView(self, ctx.author.id, guild_id)
        view.rebuild(scope, profile, world)
        embed = self.build_embed(scope, profile, world)
        if welcome is not None:
            embed.insert_field_at(0, name="🌿 While You Were Away", value=welcome, inline=False)

        view.message = await interaction.edit_original_response(
            embed=embed,
            view=view,
        )

    @commands.hybrid_command(name="idle")
    async def game(self, ctx):
        """Open the private all-in-one player command center."""
        await self._send_hub_from_context(ctx)


async def setup(bot):
    # Persistent hub dispatch (finding B1): register the DynamicItem
    # templates so presses on panels opened before a restart are routed
    # to a rehydrated view instead of dying unlogged. Registration is a
    # plain store update and extensions load inside the running loop.
    bot.add_dynamic_items(*HUB_DYNAMIC_ITEM_TYPES)
    await bot.add_cog(GameHub(bot))
