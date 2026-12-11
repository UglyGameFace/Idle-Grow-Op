from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING

import discord

if TYPE_CHECKING:
    from game_hub import GameHubView

from game_data import CONCENTRATE_TYPES, GROWTH_CYCLES
from hub_shared import (
    CASINO_GAMES,
    HUB_PAGES,
    _keno_bet_token,
    _positive_int,
    hub_custom_id,
    hub_custom_id_template,
    parse_hub_custom_id,
)
from plant_lifecycle import MAX_PLANTS_PER_ACTION
from player_ui_errors import report_player_ui_error
from utils import inv_get
from world_modes import effective_pot_capacity


def _hub_cid(view, kind: str, action: str | None = None) -> str:
    """The stable custom_id for one of a panel's components (finding B1)."""
    return hub_custom_id(
        getattr(view, "guild_id", 0) or 0,
        getattr(view, "owner_id", 0) or 0,
        kind,
        action,
    )


class HubPageSelect(discord.ui.Select):
    def __init__(self, view: "GameHubView") -> None:
        super().__init__(
            custom_id=_hub_cid(view, "page"),
            placeholder="Choose a game section…",
            min_values=1,
            max_values=1,
            row=0,
            options=[
                discord.SelectOption(
                    label=label,
                    value=key,
                    emoji=emoji,
                    default=view.page == key,
                )
                for key, label, emoji in HUB_PAGES
            ],
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        view.page = self.values[0]
        view.selected_seed = None
        view.selected_plant_quantity = "1"
        view.selected_concentrate = None
        view.selected_steal_target = None
        view.selected_casino_game = None
        await view.refresh(interaction)


class HubSeedSelect(discord.ui.Select):
    def __init__(self, view: "GameHubView", profile: dict) -> None:
        level = max(1, _positive_int(profile.get("level")) or 1)
        options = []
        for strain, config in sorted(GROWTH_CYCLES.items()):
            # Match the canonical planting inventory reader, including old
            # profiles whose seeds are still stored in the legacy list.
            amount = _positive_int(inv_get(profile, f"{strain} seed"))
            if not isinstance(config, dict) or amount <= 0:
                continue
            required = max(1, _positive_int(config.get("level_req")) or 1)
            if level < required:
                continue
            options.append(
                discord.SelectOption(
                    label=strain.title()[:100],
                    value=strain,
                    description=f"{_positive_int(amount)} seed(s) owned",
                    default=view.selected_seed == strain,
                )
            )
        if not options:
            options = [
                discord.SelectOption(
                    label="No plantable seeds owned",
                    value="__none__",
                    description="Open Shop to buy a seed.",
                )
            ]
        super().__init__(
            custom_id=_hub_cid(view, "seed"),
            placeholder="Choose a seed to plant…",
            min_values=1,
            max_values=1,
            options=options[:25],
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        value = self.values[0]
        self.view.selected_seed = None if value == "__none__" else value
        self.view.selected_plant_quantity = "1"
        await self.view.refresh(interaction)


class HubPlantQuantitySelect(discord.ui.Select):
    def __init__(self, view: "GameHubView", profile: dict, scope) -> None:
        plants = [
            plant
            for plant in profile.get("plants", []) or []
            if isinstance(plant, dict)
        ]
        free_slots = max(
            0,
            effective_pot_capacity(profile, scope) - len(plants),
        )
        owned = (
            _positive_int(inv_get(profile, f"{view.selected_seed} seed"))
            if view.selected_seed
            else 0
        )
        raw_available = min(owned, free_slots)
        available = min(raw_available, MAX_PLANTS_PER_ACTION)

        fixed = (1, 5, 10, 25)
        quantities = [amount for amount in fixed if amount <= available]
        if available > 0 and available not in quantities:
            quantities.append(available)
        if not quantities:
            quantities = [1]

        valid_values = {str(amount) for amount in quantities}
        if view.selected_plant_quantity not in valid_values:
            view.selected_plant_quantity = "1"

        options = []
        for amount in quantities:
            is_max = amount == available and available > 0
            if is_max and raw_available > MAX_PLANTS_PER_ACTION:
                label = f"{amount} • Max This Action"
            elif is_max:
                label = f"{amount} • Max Available"
            else:
                label = str(amount)
            options.append(
                discord.SelectOption(
                    label=label[:100],
                    value=str(amount),
                    description=(
                        f"Plant {amount} {view.selected_seed.title()} seed(s)"
                        if view.selected_seed
                        else "Choose a seed first"
                    )[:100],
                    default=view.selected_plant_quantity == str(amount),
                )
            )

        placeholder = (
            (
                f"Plant quantity • max {available} this action"
                if raw_available > MAX_PLANTS_PER_ACTION
                else f"Plant quantity • max {available} available"
            )
            if view.selected_seed and available > 0
            else "Choose a seed with an empty pot first"
        )
        super().__init__(
            custom_id=_hub_cid(view, "qty"),
            placeholder=placeholder[:150],
            min_values=1,
            max_values=1,
            options=options,
            row=2,
            disabled=not view.selected_seed or available <= 0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        self.view.selected_plant_quantity = self.values[0]
        await self.view.refresh(interaction)


class HubActionModal(discord.ui.Modal):
    """Keep unexpected form submission errors in the guild's normal error logs."""

    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
    ) -> None:
        # A Discord Modal is not a child of the originating View. Its failure
        # callback does not run GameHubView.on_error(), so use the shared path.
        await report_player_ui_error(
            self.hub_view.cog.bot,
            interaction,
            error,
            SimpleNamespace(label=self.title),
            surface="Game Hub modal",
        )


class HubBidModal(HubActionModal):
    def __init__(self, view: "GameHubView") -> None:
        super().__init__(title="Place Auction Bid")
        self.hub_view = view
        self.auction_id = discord.ui.TextInput(
            label="Auction ID",
            placeholder="Example: 1007",
            max_length=24,
        )
        self.amount = discord.ui.TextInput(
            label="Bid amount",
            placeholder="Example: 2500",
            max_length=20,
        )
        self.add_item(self.auction_id)
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            amount = int(str(self.amount.value).replace(",", "").replace("$", ""))
        except ValueError:
            return await interaction.response.send_message(
                "❌ Bid amount must be a whole number.",
                ephemeral=True,
            )
        if amount <= 0:
            return await interaction.response.send_message(
                "❌ Bid amount must be positive.",
                ephemeral=True,
            )
        await self.hub_view.run_command(
            interaction,
            "bid",
            auction_id=str(self.auction_id.value).strip(),
            amount=amount,
        )


class HubAuctionListModal(HubActionModal):
    def __init__(self, view: "GameHubView") -> None:
        super().__init__(title="List Item on Auction")
        self.hub_view = view
        self.item_name = discord.ui.TextInput(
            label="Inventory item",
            placeholder="Example: pager",
            max_length=80,
        )
        self.start_price = discord.ui.TextInput(
            label="Starting price",
            placeholder="Example: 1000",
            max_length=20,
        )
        self.buyout = discord.ui.TextInput(
            label="Buyout price (optional)",
            placeholder="0 for no buyout",
            required=False,
            default="0",
            max_length=20,
        )
        self.add_item(self.item_name)
        self.add_item(self.start_price)
        self.add_item(self.buyout)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            start_price = int(
                str(self.start_price.value).replace(",", "").replace("$", "")
            )
            buyout_raw = str(self.buyout.value or "0").replace(",", "").replace("$", "")
            buyout = int(buyout_raw or "0")
        except ValueError:
            return await interaction.response.send_message(
                "❌ Prices must be whole numbers.",
                ephemeral=True,
            )
        # Mirror validate_auction_prices at the modal layer (audit C5);
        # the handler keeps its own validation as the backstop.
        if start_price <= 0:
            return await interaction.response.send_message(
                "❌ Starting price must be positive.",
                ephemeral=True,
            )
        if buyout < 0:
            return await interaction.response.send_message(
                "❌ Buyout price cannot be negative.",
                ephemeral=True,
            )
        if buyout and buyout < start_price:
            return await interaction.response.send_message(
                "❌ Buyout price cannot be lower than the starting price.",
                ephemeral=True,
            )
        await self.hub_view.run_command(
            interaction,
            "auction list",
            item_name=str(self.item_name.value).strip(),
            start_price=start_price,
            buyout=buyout,
        )


class HubLaunderModal(HubActionModal):
    def __init__(self, view: "GameHubView") -> None:
        super().__init__(title="Launder Dirty Cash")
        self.hub_view = view
        self.amount = discord.ui.TextInput(
            label="Amount",
            placeholder="all or a whole number",
            default="all",
            max_length=20,
        )
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.hub_view.run_command(
            interaction,
            "launder",
            amount=str(self.amount.value).strip(),
        )


class HubConcentrateSelect(discord.ui.Select):
    def __init__(self, view: "GameHubView", profile: dict) -> None:
        level = max(1, _positive_int(profile.get("level")) or 1)
        options = []
        for name, data in CONCENTRATE_TYPES.items():
            required_level = max(1, _positive_int(data.get("level_req")) or 1)
            required_item = str(data.get("req_item") or "").strip()
            status = f"Lv {required_level}"
            if required_item:
                status += f" • needs {required_item.title()}"
            if level < required_level:
                status = f"Locked • {status}"
            options.append(
                discord.SelectOption(
                    label=name.title()[:100],
                    value=name,
                    description=status[:100],
                    default=view.selected_concentrate == name,
                )
            )
        super().__init__(
            custom_id=_hub_cid(view, "conc"),
            placeholder="Choose a concentrate to process…",
            min_values=1,
            max_values=1,
            options=options[:25],
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        self.view.selected_concentrate = self.values[0]
        await self.view.refresh(interaction)


class HubProcessModal(HubActionModal):
    def __init__(self, view: "GameHubView", concentrate_type: str) -> None:
        super().__init__(title=f"Process {concentrate_type.title()}")
        self.hub_view = view
        self.concentrate_type = concentrate_type
        self.amount = discord.ui.TextInput(
            label="Output amount (grams)",
            placeholder="Example: 5",
            default="1",
            max_length=12,
        )
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = str(self.amount.value).strip().replace(",", "")
        try:
            amount = int(raw)
        except ValueError:
            return await interaction.response.send_message(
                "❌ Amount must be a whole number.",
                ephemeral=True,
            )
        if amount <= 0:
            return await interaction.response.send_message(
                "❌ Amount must be positive.",
                ephemeral=True,
            )
        await self.hub_view.run_command(
            interaction,
            "process",
            concentrate_type=self.concentrate_type,
            amount=str(amount),
        )


class HubChatModal(HubActionModal):
    def __init__(self, view: "GameHubView") -> None:
        super().__init__(title="Ask the Plug")
        self.hub_view = view
        self.message_input = discord.ui.TextInput(
            label="Your question",
            placeholder="Ask about strains, the market, the lab, anything in the game",
            style=discord.TextStyle.paragraph,
            max_length=1000,
        )
        self.add_item(self.message_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        message = str(self.message_input.value).strip()
        if not message:
            return await interaction.response.send_message(
                "❌ Ask something first.", ephemeral=True
            )
        await self.hub_view.run_command(interaction, "chat", message=message)


class HubCrewCreateModal(HubActionModal):
    def __init__(self, view: "GameHubView") -> None:
        super().__init__(title="Create Crew")
        self.hub_view = view
        self.name_input = discord.ui.TextInput(
            label="Crew name",
            placeholder="Up to 50 characters",
            max_length=50,
        )
        self.add_item(self.name_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.hub_view.run_command(
            interaction,
            "crew create",
            name=str(self.name_input.value).strip(),
        )


class HubCrewJoinModal(HubActionModal):
    def __init__(self, view: "GameHubView") -> None:
        super().__init__(title="Join Crew")
        self.hub_view = view
        self.crew_id = discord.ui.TextInput(
            label="Crew ID",
            placeholder="Example: 48219",
            max_length=24,
        )
        self.add_item(self.crew_id)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.hub_view.run_command(
            interaction,
            "crew join",
            crew_id=str(self.crew_id.value).strip(),
        )


class HubCrewDepositModal(HubActionModal):
    def __init__(self, view: "GameHubView") -> None:
        super().__init__(title="Deposit to Crew Bank")
        self.hub_view = view
        self.amount = discord.ui.TextInput(
            label="Amount",
            placeholder="Example: 5000",
            max_length=20,
        )
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = str(self.amount.value).strip().replace(",", "").replace("$", "")
        try:
            amount = int(raw)
        except ValueError:
            return await interaction.response.send_message(
                "❌ Deposit must be a whole number.",
                ephemeral=True,
            )
        if amount <= 0:
            return await interaction.response.send_message(
                "❌ Deposit must be positive.",
                ephemeral=True,
            )
        await self.hub_view.run_command(
            interaction,
            "crew deposit",
            amount=amount,
        )


class HubCrewWithdrawModal(HubActionModal):
    def __init__(self, view: "GameHubView") -> None:
        super().__init__(title="Withdraw from Crew Bank")
        self.hub_view = view
        self.amount = discord.ui.TextInput(
            label="Amount",
            placeholder="Example: 5000",
            max_length=20,
        )
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = str(self.amount.value).strip().replace(",", "").replace("$", "")
        try:
            amount = int(raw)
        except ValueError:
            return await interaction.response.send_message(
                "❌ Withdrawal must be a whole number.",
                ephemeral=True,
            )
        if amount <= 0:
            return await interaction.response.send_message(
                "❌ Withdrawal must be positive.",
                ephemeral=True,
            )
        await self.hub_view.run_command(
            interaction,
            "crew withdraw",
            amount=amount,
        )


class HubStealTargetSelect(discord.ui.UserSelect):
    def __init__(self, view: "GameHubView", *, disabled: bool = False) -> None:
        # The panel rebuilds this picker on every refresh. Without the
        # already-picked player passed back as a default value, Discord
        # renders the rebuilt picker empty, so the selection looks
        # deselected even though the view still holds the target.
        default_values = []
        target = getattr(view, "selected_steal_target", None)
        target_id = getattr(target, "id", None)
        if target_id:
            default_values = [
                discord.SelectDefaultValue(
                    id=int(target_id),
                    type=discord.SelectDefaultValueType.user,
                )
            ]
        super().__init__(
            custom_id=_hub_cid(view, "steal"),
            placeholder="Choose a player to rob…",
            min_values=1,
            max_values=1,
            row=1,
            disabled=disabled,
            default_values=default_values,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        self.view.selected_steal_target = self.values[0]
        await self.view.refresh(interaction)


class HubCasinoGameSelect(discord.ui.Select):
    def __init__(self, view: "GameHubView") -> None:
        super().__init__(
            custom_id=_hub_cid(view, "casino"),
            placeholder="Choose a casino game…",
            min_values=1,
            max_values=1,
            row=1,
            options=[
                discord.SelectOption(
                    label=label,
                    value=key,
                    emoji=emoji,
                    default=view.selected_casino_game == key,
                )
                for key, label, emoji in CASINO_GAMES
            ],
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        self.view.selected_casino_game = self.values[0]
        await self.view.refresh(interaction)


class HubCasinoBetModal(HubActionModal):
    def __init__(self, view: "GameHubView", game: str) -> None:
        game_labels = {key: label for key, label, _emoji in CASINO_GAMES}
        super().__init__(title=f"Play {game_labels.get(game, game.title())}")
        self.hub_view = view
        self.game = game
        self.bet = discord.ui.TextInput(
            label="Bet",
            placeholder="100, 1k, half, all, or 25%",
            default="200" if game == "blackjack" else "100",
            max_length=20,
        )
        self.add_item(self.bet)
        self.choice = None
        self.extra = None

        choices = {
            "coinflip": ("Heads or tails", "heads"),
            "hilo": ("High, low, or 7", "high"),
            "rps": ("Rock, paper, or scissors", "rock"),
            "cups": ("Cup 1, 2, or 3", "1"),
            "roulette": ("Bet target", "red"),
            "crash": ("Cashout multiplier", "2.0"),
            "dice": ("Over or under", "over"),
            "keno": ("Picks 1-40 (up to 3)", "7"),
        }
        if game in choices:
            label, default = choices[game]
            self.choice = discord.ui.TextInput(
                label=label,
                default=default,
                max_length=50,
            )
            self.add_item(self.choice)
        if game == "dice":
            self.extra = discord.ui.TextInput(
                label="Target number (2-98)",
                default="50",
                max_length=3,
            )
            self.add_item(self.extra)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bet = str(self.bet.value).strip() or "100"
        choice = str(self.choice.value).strip() if self.choice is not None else ""

        if self.game == "slots":
            return await self.hub_view.run_command(
                interaction,
                "slots",
                amount=bet,
            )
        if self.game == "coinflip":
            return await self.hub_view.run_command(
                interaction,
                "coinflip",
                arg1=choice or "heads",
                arg2=bet,
            )
        if self.game == "blackjack":
            return await self.hub_view.run_command(
                interaction,
                "blackjack",
                bet=bet,
            )
        if self.game == "roulette":
            return await self.hub_view.run_command(
                interaction,
                "roulette",
                arg1=choice or "red",
                arg2=bet,
            )
        if self.game == "hilo":
            return await self.hub_view.run_command(
                interaction,
                "hilo",
                arg1=choice or "high",
                arg2=bet,
            )
        if self.game == "rps":
            return await self.hub_view.run_command(
                interaction,
                "rps",
                arg1=choice or "rock",
                arg2=bet,
            )
        if self.game == "cups":
            return await self.hub_view.run_command(
                interaction,
                "cups",
                arg1=choice or "1",
                arg2=bet,
            )
        if self.game == "wheel":
            return await self.hub_view.run_command(
                interaction,
                "wheel",
                bet=bet,
            )
        if self.game == "crash":
            try:
                cashout = float(choice or "2.0")
            except ValueError:
                return await interaction.response.send_message(
                    "❌ Cashout multiplier must be a number.",
                    ephemeral=True,
                )
            # The handler clamps silently to this range (audit C4);
            # reject at the modal so the player hears about it instead.
            if not 1.1 <= cashout <= 50.0:
                return await interaction.response.send_message(
                    "❌ Cashout multiplier must be between 1.1 and 50.0.",
                    ephemeral=True,
                )
            return await self.hub_view.run_command(
                interaction,
                "crash",
                bet=bet,
                cashout=cashout,
            )
        if self.game == "dice":
            try:
                target = int(str(self.extra.value).strip()) if self.extra is not None else 50
            except ValueError:
                return await interaction.response.send_message(
                    "❌ Dice target must be a whole number.",
                    ephemeral=True,
                )
            return await self.hub_view.run_command(
                interaction,
                "dice",
                bet=bet,
                guess=choice or "over",
                target=target,
            )
        if self.game == "keno":
            raw_picks = (
                choice.replace(",", " ")
                .replace("/", " ")
                .split()
            )
            picks = []
            for raw in raw_picks:
                try:
                    pick = int(raw)
                except ValueError:
                    return await interaction.response.send_message(
                        "❌ Keno picks must be whole numbers from 1 to 40.",
                        ephemeral=True,
                    )
                if pick < 1 or pick > 40:
                    return await interaction.response.send_message(
                        "❌ Keno picks must be between 1 and 40.",
                        ephemeral=True,
                    )
                if pick not in picks:
                    picks.append(pick)
            picks = picks[:3]
            if not picks:
                return await interaction.response.send_message(
                    "❌ Choose at least one Keno number.",
                    ephemeral=True,
                )
            values = [str(value) for value in picks]
            return await self.hub_view.run_command(
                interaction,
                "keno",
                arg1=values[0] if len(values) > 0 else None,
                arg2=values[1] if len(values) > 1 else None,
                arg3=values[2] if len(values) > 2 else None,
                arg4=_keno_bet_token(bet),
            )

        await interaction.response.send_message(
            "⚠️ That casino game is not available from the panel.",
            ephemeral=True,
        )


class HubActionButton(discord.ui.Button):
    def __init__(
        self,
        *,
        action: str,
        label: str,
        emoji: str,
        style: discord.ButtonStyle,
        row: int,
        custom_id: str,
        disabled: bool = False,
    ) -> None:
        super().__init__(
            custom_id=custom_id,
            label=label,
            emoji=emoji,
            style=style,
            row=row,
            disabled=disabled,
        )
        self.action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.view.dispatch_action(interaction, self.action)


# ---------------------------------------------------------------------------
# Persistent dispatch (audit finding B1).
#
# discord.py consults registered DynamicItem templates on EVERY component
# press, before the tracked-view lookup. These classes therefore stand
# down whenever the panel's own GameHubView is still tracked in this
# process (the normal flow is untouched), and take over only when no view
# is tracked for the message — i.e. the panel was opened before a bot
# restart. The takeover path never trusts the press: the guild+owner are
# parsed from the custom_id, the pressing user must match the owner in
# that guild, and a fresh GameHubView is built for exactly that pair, with
# its transient state recovered from the component payload Discord still
# renders on the message (the page and picker defaults the panel was last
# drawn with). No state is shared between players: each press builds its
# own view, and the view's action lock is the cog's per-panel lock.
# ---------------------------------------------------------------------------


def _recovered_panel_state(message) -> dict:
    """Transient hub state as last rendered on the panel message.

    Every hub render marks the current page and picker selections as the
    components' defaults, so the payload of an orphaned panel still says
    which page it was on and what was picked. Anything unparseable is
    simply absent; the caller falls back to a fresh panel state.
    """
    recovered: dict = {}
    for row in getattr(message, "components", None) or []:
        for component in getattr(row, "children", None) or []:
            parsed = parse_hub_custom_id(getattr(component, "custom_id", None))
            if parsed is None:
                continue
            _guild_id, _owner_id, kind, _action = parsed
            if kind == "steal":
                defaults = getattr(component, "default_values", None) or []
                if defaults:
                    target_id = getattr(defaults[0], "id", None)
                    if target_id:
                        recovered["steal"] = int(target_id)
                continue
            for option in getattr(component, "options", None) or []:
                if getattr(option, "default", False):
                    recovered[kind] = option.value
                    break
    return recovered


class _HubDynamicItemBase:
    """Gate + rehydration shared by every hub DynamicItem."""

    guild_id: int
    owner_id: int

    def _message_is_tracked(self, interaction: discord.Interaction) -> bool:
        """True when a live GameHubView in this process owns the panel.

        discord.py runs dynamic dispatch alongside tracked-view dispatch;
        when the panel's view is alive it handles the press itself, so the
        dynamic item must not answer a second time.
        """
        try:
            store = interaction.client._connection._view_store
            message = interaction.message
            return bool(
                message is not None and store.is_message_tracked(message.id)
            )
        except AttributeError:
            return False

    async def _rehydrated_view(self, interaction: discord.Interaction, *, check_lock: bool):
        """A fresh GameHubView for this press, or None after feedback.

        Mirrors GameHubView.interaction_check: the press must come from
        the panel's owner in the panel's guild, and (for selects, whose
        live callbacks are gated by the same check) no other action for
        this panel may be in flight.
        """
        if interaction.user.id != self.owner_id or interaction.guild_id != self.guild_id:
            await interaction.response.send_message(
                "❌ This game panel belongs to another player or server.",
                ephemeral=True,
            )
            return None
        bot = interaction.client
        cog = bot.get_cog("GameHub") if bot is not None else None
        if cog is None:
            await interaction.response.send_message(
                "⚠️ The game panel is temporarily unavailable.",
                ephemeral=True,
            )
            return None

        # game_hub imports this module at load time; the reverse import is
        # safe here because callbacks only run after both are loaded.
        from game_hub import GameHubView

        recovered = _recovered_panel_state(interaction.message)
        view = GameHubView(
            cog,
            self.owner_id,
            self.guild_id,
            page=recovered.get("page") or "home",
        )
        if recovered.get("seed"):
            view.selected_seed = recovered["seed"]
        if recovered.get("qty"):
            view.selected_plant_quantity = recovered["qty"]
        if recovered.get("conc"):
            view.selected_concentrate = recovered["conc"]
        if recovered.get("casino"):
            view.selected_casino_game = recovered["casino"]
        if recovered.get("steal"):
            # The steal handler only reads target.id; the member object
            # itself does not survive a restart and is not needed.
            view.selected_steal_target = SimpleNamespace(id=recovered["steal"])

        if check_lock and view._action_lock.locked():
            await interaction.response.send_message(
                "⏳ Your previous game action is still finishing. No duplicate action was started.",
                ephemeral=True,
            )
            return None
        return view

    async def _run(self, interaction: discord.Interaction, *, check_lock: bool, apply) -> None:
        if self._message_is_tracked(interaction):
            return
        view = await self._rehydrated_view(interaction, check_lock=check_lock)
        if view is None:
            return
        try:
            await apply(view, interaction)
        except Exception as exc:
            await report_player_ui_error(
                interaction.client,
                interaction,
                exc,
                self.item,
                surface="Game Hub",
            )

    def _values(self) -> list:
        return list(getattr(self.item, "values", None) or [])


class HubPageSelectDynamic(
    _HubDynamicItemBase, discord.ui.DynamicItem[discord.ui.Select], template=hub_custom_id_template("page")
):
    def __init__(self, item, *, guild_id: int, owner_id: int) -> None:
        super().__init__(item)
        self.guild_id = guild_id
        self.owner_id = owner_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item, guild_id=int(match["guild"]), owner_id=int(match["owner"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        async def apply(view, interaction):
            values = self._values()
            if not values:
                return
            view.page = values[0]
            view.selected_seed = None
            view.selected_plant_quantity = "1"
            view.selected_concentrate = None
            view.selected_steal_target = None
            view.selected_casino_game = None
            await view.refresh(interaction)

        await self._run(interaction, check_lock=True, apply=apply)


class HubSeedSelectDynamic(
    _HubDynamicItemBase, discord.ui.DynamicItem[discord.ui.Select], template=hub_custom_id_template("seed")
):
    def __init__(self, item, *, guild_id: int, owner_id: int) -> None:
        super().__init__(item)
        self.guild_id = guild_id
        self.owner_id = owner_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item, guild_id=int(match["guild"]), owner_id=int(match["owner"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        async def apply(view, interaction):
            values = self._values()
            if not values:
                return
            view.selected_seed = None if values[0] == "__none__" else values[0]
            view.selected_plant_quantity = "1"
            await view.refresh(interaction)

        await self._run(interaction, check_lock=True, apply=apply)


class HubPlantQuantitySelectDynamic(
    _HubDynamicItemBase, discord.ui.DynamicItem[discord.ui.Select], template=hub_custom_id_template("qty")
):
    def __init__(self, item, *, guild_id: int, owner_id: int) -> None:
        super().__init__(item)
        self.guild_id = guild_id
        self.owner_id = owner_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item, guild_id=int(match["guild"]), owner_id=int(match["owner"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        async def apply(view, interaction):
            values = self._values()
            if not values:
                return
            view.selected_plant_quantity = values[0]
            await view.refresh(interaction)

        await self._run(interaction, check_lock=True, apply=apply)


class HubConcentrateSelectDynamic(
    _HubDynamicItemBase, discord.ui.DynamicItem[discord.ui.Select], template=hub_custom_id_template("conc")
):
    def __init__(self, item, *, guild_id: int, owner_id: int) -> None:
        super().__init__(item)
        self.guild_id = guild_id
        self.owner_id = owner_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item, guild_id=int(match["guild"]), owner_id=int(match["owner"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        async def apply(view, interaction):
            values = self._values()
            if not values:
                return
            view.selected_concentrate = values[0]
            await view.refresh(interaction)

        await self._run(interaction, check_lock=True, apply=apply)


class HubCasinoGameSelectDynamic(
    _HubDynamicItemBase, discord.ui.DynamicItem[discord.ui.Select], template=hub_custom_id_template("casino")
):
    def __init__(self, item, *, guild_id: int, owner_id: int) -> None:
        super().__init__(item)
        self.guild_id = guild_id
        self.owner_id = owner_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item, guild_id=int(match["guild"]), owner_id=int(match["owner"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        async def apply(view, interaction):
            values = self._values()
            if not values:
                return
            view.selected_casino_game = values[0]
            await view.refresh(interaction)

        await self._run(interaction, check_lock=True, apply=apply)


class HubStealTargetSelectDynamic(
    _HubDynamicItemBase, discord.ui.DynamicItem[discord.ui.UserSelect], template=hub_custom_id_template("steal")
):
    def __init__(self, item, *, guild_id: int, owner_id: int) -> None:
        super().__init__(item)
        self.guild_id = guild_id
        self.owner_id = owner_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item, guild_id=int(match["guild"]), owner_id=int(match["owner"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        async def apply(view, interaction):
            values = self._values()
            if not values:
                return
            view.selected_steal_target = values[0]
            await view.refresh(interaction)

        await self._run(interaction, check_lock=True, apply=apply)


class HubActionButtonDynamic(
    _HubDynamicItemBase, discord.ui.DynamicItem[discord.ui.Button], template=hub_custom_id_template("act")
):
    def __init__(self, item, *, guild_id: int, owner_id: int, action: str) -> None:
        super().__init__(item)
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.action = action

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(
            item,
            guild_id=int(match["guild"]),
            owner_id=int(match["owner"]),
            action=match["action"],
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        async def apply(view, interaction):
            await view.dispatch_action(interaction, self.action)

        # dispatch_action applies the single-flight lock itself, exactly
        # as it does for a press on the live view.
        await self._run(interaction, check_lock=False, apply=apply)


HUB_DYNAMIC_ITEM_TYPES = (
    HubPageSelectDynamic,
    HubSeedSelectDynamic,
    HubPlantQuantitySelectDynamic,
    HubConcentrateSelectDynamic,
    HubCasinoGameSelectDynamic,
    HubStealTargetSelectDynamic,
    HubActionButtonDynamic,
)
