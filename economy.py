import asyncio
import logging
import time

import discord
from discord.ext import commands
from panel_actions import panel_action
from responder import GameResponder
from market_core import market_board, strain_price_multiplier
from seasons import season_at, spotlight_multiplier

from economy_integrity import (
    concentrate_unit_value,
    round_half_up,
    stock_input_value,
    pot_upgrade_capacity,
    require_positive_amount,
    validate_auction_prices,
    validate_bid_amount,
)
from persistence_context import GuildContextRequired, require_guild_id
from progression_core import add_progress, check_achievements, prestige_multiplier
from player_ui_errors import report_player_ui_error
from game_data import (
    CONCENTRATE_TYPES,
    GROWTH_CYCLES,
    POT_UPGRADE_LIMITS,
    SHOP_ITEMS,
)
from utils import (
    _shop_price,
    _inv_dict,
    inv_add,
    inv_get,
    inv_take,
    jail_guard,
    jail_left_seconds,
)
from world_modes import (
    WorldModeDenied,
    effective_market_multiplier,
    require_multiplayer,
    resolve_game_scope,
)


logger = logging.getLogger(__name__)

#: Discord caps a select at 25 options; the shop item select pages
#: through the category at this size instead of truncating (finding D16).
SHOP_PAGE_SIZE = 25


def _shop_section(item: dict) -> str:
    item_type = str(item.get("type", "misc"))
    if "seed" in item_type:
        return "seeds"
    if any(token in item_type for token in ("equipment", "pot", "tool", "automation")):
        return "equipment"
    return "misc"


class ShopCategorySelect(discord.ui.Select):
    def __init__(self, view: "ShopView") -> None:
        options = [
            discord.SelectOption(label="All Items", value="all", emoji="🛒"),
            discord.SelectOption(label="Seeds", value="seeds", emoji="🌱"),
            discord.SelectOption(label="Equipment", value="equipment", emoji="💡"),
            discord.SelectOption(label="Misc", value="misc", emoji="🔧"),
        ]
        for option in options:
            option.default = option.value == view.category
        super().__init__(
            placeholder="Choose a shop category…",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
            custom_id="shop:category",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        view.category = self.values[0]
        view.selected_item = None
        view.purchase_quantity = "1"
        view.item_page = 0
        await view.refresh(interaction)


class ShopQuantitySelect(discord.ui.Select):
    def __init__(self, view: "ShopView", profile: dict) -> None:
        selected = view.selected_item
        item = SHOP_ITEMS.get(selected or "")
        item_type = str((item or {}).get("type", ""))
        repeatable = item_type == "seed"
        cost = max(0, _shop_price(item or {}))
        wallet = max(0, int(profile.get("grams", 0) or 0))
        options = [
            discord.SelectOption(
                label="1",
                value="1",
                description=(f"${cost:,} total" if cost else "Buy one"),
                default=view.purchase_quantity == "1",
            )
        ]
        if repeatable:
            for amount in (5, 10, 25, 50, 100):
                options.append(
                    discord.SelectOption(
                        label=f"{amount}",
                        value=str(amount),
                        description=f"${cost * amount:,} total",
                        default=view.purchase_quantity == str(amount),
                    )
                )
            max_affordable = wallet // cost if cost > 0 else 0
            if max_affordable > 0:
                options.append(
                    discord.SelectOption(
                        label=f"Max Affordable • {max_affordable}"[:100],
                        value="max",
                        description=f"Spend ${cost * max_affordable:,}"[:100],
                        default=view.purchase_quantity == "max",
                    )
                )
        super().__init__(
            placeholder=(
                "Choose purchase quantity…"
                if repeatable
                else "Quantity • unique/upgrades buy one at a time"
            ),
            min_values=1,
            max_values=1,
            options=options,
            row=2,
            disabled=selected is None or not repeatable,
            custom_id="shop:quantity",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        self.view.purchase_quantity = self.values[0]
        await self.view.refresh(interaction)


class ShopItemSelect(discord.ui.Select):
    def __init__(self, view: "ShopView", profile: dict) -> None:
        items = view.category_items()
        page_count = view.item_page_count()
        start = view.item_page * SHOP_PAGE_SIZE
        level = max(1, int(profile.get("level", 1) or 1))
        options = []
        for name, item in items[start : start + SHOP_PAGE_SIZE]:
            cost = _shop_price(item)
            required = max(1, int(item.get("level_req", 1) or 1))
            owned = inv_get(profile, name)
            status = "Owned" if owned and item.get("type") in {"equipment", "tool", "defense", "automation"} else f"Lv {required}"
            if item.get("type") == "pot_upgrade":
                try:
                    pot_upgrade_capacity(profile, name, POT_UPGRADE_LIMITS)
                except ValueError:
                    status = "Maxed"
            if level < required:
                status = f"Locked • Lv {required}"
            options.append(
                discord.SelectOption(
                    label=name.title()[:100],
                    value=name,
                    description=f"${cost:,} • {status}"[:100],
                    default=name == view.selected_item,
                )
            )
        if not options:
            options = [
                discord.SelectOption(
                    label="No items in this category",
                    value="__none__",
                    description="Choose another category.",
                )
            ]
        placeholder = "Choose an item to inspect or buy…"
        if page_count > 1:
            # The paging must be visible, never silent (finding D16).
            placeholder = (
                f"Choose an item… page {view.item_page + 1} of {page_count} "
                "(use ◀ ▶ below for more)"
            )
        super().__init__(
            placeholder=placeholder,
            min_values=1,
            max_values=1,
            options=options,
            row=1,
            custom_id="shop:item",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        value = self.values[0]
        view.selected_item = None if value == "__none__" else value
        view.purchase_quantity = "1"
        await view.refresh(interaction)


class ShopView(discord.ui.View):
    def __init__(
        self,
        cog: "Economy",
        owner_id: int,
        guild_id: int,
        *,
        category: str = "all",
        timeout: float = 300,
    ) -> None:
        super().__init__(timeout=timeout)
        self.cog = cog
        self.owner_id = int(owner_id)
        self.guild_id = int(guild_id)
        self.category = category if category in {"all", "seeds", "equipment", "misc"} else "all"
        self.selected_item: str | None = None
        self.purchase_quantity: str = "1"
        self.item_page: int = 0
        self.message = None
        self._purchase_lock = asyncio.Lock()

    def category_items(self) -> list:
        """The (name, item) pairs in the current category, in catalog order."""
        return [
            (name, item)
            for name, item in SHOP_ITEMS.items()
            if self.category == "all" or _shop_section(item) == self.category
        ]

    def item_page_count(self) -> int:
        count = len(self.category_items())
        return max(1, (count + SHOP_PAGE_SIZE - 1) // SHOP_PAGE_SIZE)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "❌ This shop belongs to another player.",
                ephemeral=True,
            )
            return False
        if interaction.guild_id != self.guild_id:
            await interaction.response.send_message(
                "❌ This shop belongs to another server.",
                ephemeral=True,
            )
            return False
        if self._purchase_lock.locked() and not self._is_navigation_interaction(interaction):
            await interaction.response.send_message(
                "⏳ Your purchase is still finishing. No duplicate purchase was started.",
                ephemeral=True,
            )
            return False
        return True

    @staticmethod
    def _is_navigation_interaction(interaction: discord.Interaction) -> bool:
        """True when the press only navigates the shop (audit finding D2).

        Selects, Refresh and Close stay usable while a purchase holds the
        lock; only the Buy button is single-flighted. Anything that cannot
        be positively identified as navigation is treated as a purchase
        attempt (lock applies).
        """
        data = getattr(interaction, "data", None)
        if not isinstance(data, dict):
            return False
        custom_id = data.get("custom_id")
        if custom_id in {"shop:category", "shop:item", "shop:quantity", "shop:refresh", "shop:close", "shop:prev", "shop:next"}:
            return True
        # Select menus carry a select component_type (3/5/6/7/8).
        return data.get("component_type") in (3, 5, 6, 7, 8)

    @staticmethod
    def _interaction_age_seconds(interaction: discord.Interaction) -> float | None:
        created_at = getattr(interaction, "created_at", None)
        if created_at is None:
            return None
        try:
            return max(0.0, time.time() - created_at.timestamp())
        except (AttributeError, TypeError, ValueError):
            return None

    def rebuild(self, profile: dict) -> None:
        self.item_page = min(self.item_page, self.item_page_count() - 1)
        self.clear_items()
        self.add_item(ShopCategorySelect(self))
        self.add_item(ShopItemSelect(self, profile))
        # Quantity only exists for repeatables (audit C1): for anything
        # else the quantity select rendered permanently disabled in its
        # row, so omit it entirely until a seed is selected.
        selected = SHOP_ITEMS.get(self.selected_item or "")
        if str((selected or {}).get("type", "")) == "seed":
            self.add_item(ShopQuantitySelect(self, profile))

        buy = discord.ui.Button(
            label="Buy Selected",
            emoji="💳",
            style=discord.ButtonStyle.success,
            row=3,
            disabled=self.selected_item is None,
            custom_id="shop:buy",
        )
        buy.callback = self.buy_selected
        self.add_item(buy)

        refresh = discord.ui.Button(
            label="Refresh",
            emoji="🔄",
            style=discord.ButtonStyle.secondary,
            row=3,
            custom_id="shop:refresh",
        )
        refresh.callback = self.refresh_button
        self.add_item(refresh)

        close = discord.ui.Button(
            label="Close",
            emoji="✖️",
            style=discord.ButtonStyle.danger,
            row=3,
            custom_id="shop:close",
        )
        close.callback = self.close_button
        self.add_item(close)

        page_count = self.item_page_count()
        prev_button = discord.ui.Button(
            label="◀ Prev",
            style=discord.ButtonStyle.secondary,
            row=3,
            disabled=self.item_page <= 0,
            custom_id="shop:prev",
        )
        prev_button.callback = self.page_prev
        self.add_item(prev_button)

        next_button = discord.ui.Button(
            label="Next ▶",
            style=discord.ButtonStyle.secondary,
            row=3,
            disabled=self.item_page >= page_count - 1,
            custom_id="shop:next",
        )
        next_button.callback = self.page_next
        self.add_item(next_button)

    async def page_prev(self, interaction: discord.Interaction) -> None:
        self.item_page = max(0, self.item_page - 1)
        await self.refresh(interaction)

    async def page_next(self, interaction: discord.Interaction) -> None:
        self.item_page = min(self.item_page_count() - 1, self.item_page + 1)
        await self.refresh(interaction)

    async def state(self):
        return await self.cog._profile_for(self.guild_id, self.owner_id)

    async def refresh(
        self,
        interaction: discord.Interaction,
        *,
        notice: str | None = None,
    ) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer()

        scope, profile = await self.state()
        self.rebuild(profile)
        embed = self.cog.build_shop_embed(
            scope,
            profile,
            category=self.category,
            selected_item=self.selected_item,
            selected_quantity=self.purchase_quantity,
            notice=notice,
        )
        message = self.message or interaction.message
        if message is not None:
            edited = await message.edit(embed=embed, view=self)
            if edited is not None:
                self.message = edited

    async def buy_selected(self, interaction: discord.Interaction) -> None:
        if not self.selected_item:
            return await interaction.response.send_message(
                "Choose an item first.",
                ephemeral=True,
            )
        if self._purchase_lock.locked():
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "⏳ Your purchase is still finishing. No duplicate purchase was started.",
                    ephemeral=True,
                )
            return

        async with self._purchase_lock:
            buy_button = next(
                (
                    child
                    for child in self.children
                    if getattr(child, "label", None) == "Buy Selected"
                ),
                None,
            )
            if buy_button is not None:
                buy_button.disabled = True
                buy_button.label = "Buying…"

            age = self._interaction_age_seconds(interaction)
            if age is not None and age >= 1.0:
                logger.warning(
                    "Late Shop interaction dispatch guild=%s user=%s age=%.3fs",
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
                            "Shop interaction acknowledgement failed guild=%s user=%s error=%s",
                            self.guild_id,
                            self.owner_id,
                            exc,
                        )
                        raise
                ack_elapsed = time.monotonic() - ack_started
                if ack_elapsed >= 1.0:
                    logger.warning(
                        "Slow Shop interaction acknowledgement guild=%s user=%s elapsed=%.3fs",
                        self.guild_id,
                        self.owner_id,
                        ack_elapsed,
                    )

                scope, profile = await self.state()
                if jail_left_seconds(profile) > 0:
                    return await self.refresh(
                        interaction,
                        notice="🚔 You cannot shop while jailed.",
                    )

                quantity = self.cog.resolve_shop_quantity(
                    profile,
                    self.selected_item,
                    self.purchase_quantity,
                )
                _success, message = await self.cog._purchase_item(
                    scope,
                    profile,
                    self.owner_id,
                    self.selected_item,
                    quantity=quantity,
                )
                await self.refresh(interaction, notice=message)
            finally:
                if buy_button is not None and buy_button in self.children:
                    buy_button.disabled = False
                    buy_button.label = "Buy Selected"
                    if self.message is not None:
                        try:
                            await self.message.edit(view=self)
                        except discord.HTTPException:
                            pass

    async def refresh_button(self, interaction: discord.Interaction) -> None:
        await self.refresh(interaction)

    async def close_button(self, interaction: discord.Interaction) -> None:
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
            surface="Shop",
        )

    async def on_timeout(self) -> None:
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
        self.stop()


class Economy(commands.Cog):
    """Server-local economy, inventory, shop, sales, and auctions."""

    def __init__(self, bot):
        self.bot = bot

    async def cog_check(self, ctx):
        try:
            require_guild_id(ctx)
        except GuildContextRequired as exc:
            await ctx.send(f"❌ {exc}.")
            return False
        return True

    async def _profile_for(self, guild_id: int, user_id: int):
        scope = await resolve_game_scope(self.bot.db, int(guild_id), int(user_id))
        profile = await self.bot.db.get_profile(scope.scope_id, int(user_id))
        return scope, profile

    async def _profile(self, ctx, user_id=None):
        guild_id = require_guild_id(ctx)
        resolved_user_id = ctx.author.id if user_id is None else int(user_id)
        return await self._profile_for(guild_id, resolved_user_id)

    async def _world(self, ctx, user_id=None):
        guild_id = require_guild_id(ctx)
        resolved_user_id = ctx.author.id if user_id is None else int(user_id)
        scope = await resolve_game_scope(self.bot.db, guild_id, resolved_user_id)
        world = await self.bot.db.get_world(scope.scope_id)
        return scope, world


    @panel_action("market", cog="Economy")
    async def market(self, ctx):
        """Show current strain prices and the market mood."""
        ctx = GameResponder.from_context(ctx)
        scope, user = await self._profile(ctx)
        world = await self.bot.db.get_world(scope.scope_id)
        mood = effective_market_multiplier(world, scope)
        board = market_board(world)
        lines = []
        for name, mult in board:
            base_value = int(GROWTH_CYCLES.get(name, {}).get("base_value", 0))
            display = GROWTH_CYCLES.get(name, {}).get("display_name", name.title())
            marker = "📈 " if mult >= 1.15 else "📉 " if mult <= 0.85 else ""
            lines.append(
                f"{marker}**{display}** — {int(mult * 100)}% "
                f"(${max(0, int(base_value * mult)):,}/g)"
            )
        embed = discord.Embed(title="📊 Strain Market", color=discord.Color.gold())
        event = world.get("event") or {}
        mood_line = f"Market mood: **{int(mood * 100)}%** · Weather: **{world.get('weather', 'Unknown')}**"
        if event.get("name"):
            mood_line += f" · 🚨 **{event['name']}** active"
        embed.add_field(name="Conditions", value=mood_line, inline=False)
        active_season = season_at()
        if active_season is not None:
            season, _key, ends_on = active_season
            spotlight_display = GROWTH_CYCLES.get(season.spotlight_strain, {}).get(
                "display_name", season.spotlight_strain.title()
            )
            embed.add_field(
                name=f"{season.emoji} {season.name} — ends {ends_on.isoformat()}",
                value=(
                    f"**{spotlight_display}** sells for **+25%** all season. "
                    "Season goals and rewards: `/season`"
                ),
                inline=False,
            )
        embed.add_field(
            name="Street Prices (before mood, district & prestige)",
            value="\n".join(lines),
            inline=False,
        )
        embed.set_footer(
            text="Prices move every 15 minutes. Sell into a surge, plant what is climbing."
        )
        await ctx.send(embed=embed)

    @panel_action("leaderboard", cog="Economy")
    async def leaderboard(self, ctx):
        guild_id = require_guild_id(ctx)
        scope = await resolve_game_scope(self.bot.db, guild_id, ctx.author.id)
        try:
            require_multiplayer(scope, "leaderboard")
        except WorldModeDenied as exc:
            return await ctx.send(str(exc))
        rows = await self.bot.db.list_guild_leaderboard(scope.scope_id, limit=10)
        lines = []
        for index, (user_id, amount) in enumerate(rows):
            user_id = int(user_id)
            amount = max(0, int(amount))
            member = ctx.guild.get_member(user_id)
            name = member.display_name if member else f"User {user_id}"
            rank = "🥇" if index == 0 else "🥈" if index == 1 else "🥉" if index == 2 else f"#{index + 1}"
            lines.append(f"{rank} **{name}**: ${amount:,}")
        title = "🏆 Open World Leaderboard" if scope.cross_server else "🏆 Server Leaderboard"
        embed = discord.Embed(
            title=title,
            description="\n".join(lines) or "No players yet.",
            color=discord.Color.gold(),
        )
        await ctx.send(embed=embed)

    @panel_action("inventory", cog="Economy")
    async def inventory(self, ctx):
        scope, user = await self._profile(ctx)
        items = _inv_dict(user)
        flower = user.get("flower_stash", {})
        concentrates = user.get("concentrates", {})
        items_desc = "\n".join(
            f"**{name.title()}**: x{count}" for name, count in sorted(items.items()) if int(count) > 0
        ) or "Nothing."
        flower_desc = "\n".join(
            f"🌿 **{name.title()}**: {count}g" for name, count in sorted(flower.items()) if int(count) > 0
        ) or "Empty."
        concentrate_desc = "\n".join(
            f"🍯 **{name.title()}**: {count}g"
            for name, count in sorted(concentrates.items())
            if int(count) > 0
        ) or "Empty."
        embed = discord.Embed(title=f"🎒 {ctx.author.name}'s Inventory", color=discord.Color.blue())
        embed.description = f"**Active save:** {scope.emoji} {scope.label}"
        embed.add_field(name="💳 Wallet", value=f"${max(0, int(user.get('grams', 0))):,}", inline=False)
        embed.add_field(name="📦 Items", value=items_desc, inline=True)
        embed.add_field(name="🧱 Flower", value=flower_desc, inline=True)
        embed.add_field(name="⚗️ Concentrates", value=concentrate_desc, inline=True)
        await ctx.send(embed=embed)

    def build_shop_embed(
        self,
        scope,
        profile: dict,
        *,
        category: str = "all",
        selected_item: str | None = None,
        selected_quantity: str = "1",
        notice: str | None = None,
    ) -> discord.Embed:
        wallet = max(0, int(profile.get("grams", 0) or 0))
        level = max(1, int(profile.get("level", 1) or 1))
        title = {
            "all": "🛒 Idle Grow Shop",
            "seeds": "🌱 Seed Shop",
            "equipment": "💡 Equipment Shop",
            "misc": "🔧 Misc Shop",
        }.get(category, "🛒 Idle Grow Shop")
        embed = discord.Embed(title=title, color=discord.Color.gold())
        embed.description = (
            f"**Save:** {scope.emoji} {scope.label}\n"
            f"💵 **Wallet:** ${wallet:,}  •  ⭐ **Level:** {level}\n"
            "Use the menus below to browse and buy. No command memorization required."
        )
        if notice:
            embed.add_field(name="Latest Action", value=notice[:1024], inline=False)

        if selected_item and selected_item in SHOP_ITEMS:
            item = SHOP_ITEMS[selected_item]
            cost = _shop_price(item)
            required = max(1, int(item.get("level_req", 1) or 1))
            owned = max(0, int(inv_get(profile, selected_item)))
            state = "✅ Available"
            if level < required:
                state = f"🔒 Requires Level {required}"
            elif wallet < cost:
                state = f"💸 Need ${cost - wallet:,} more"
            elif item.get("type") in {"equipment", "tool", "defense", "automation"} and owned:
                state = "✅ Already owned"
            elif item.get("type") == "pot_upgrade":
                try:
                    pot_upgrade_capacity(profile, selected_item, POT_UPGRADE_LIMITS)
                except ValueError:
                    state = "🚫 Upgrade limit reached"
            if item.get("type") == "seed":
                if selected_quantity == "max":
                    resolved_quantity = wallet // cost if cost > 0 else 1
                    quantity_label = f"Max Affordable (x{resolved_quantity})"
                else:
                    try:
                        resolved_quantity = max(1, int(selected_quantity or 1))
                    except (TypeError, ValueError):
                        resolved_quantity = 1
                    quantity_label = f"x{resolved_quantity}"
            else:
                resolved_quantity = 1
                quantity_label = "x1"

            total_cost = cost * max(1, resolved_quantity)
            if state == "✅ Available" and wallet < total_cost:
                state = f"💸 Need ${total_cost - wallet:,} more"

            details = [
                f"💰 **Price:** ${cost:,} each",
                f"🧺 **Purchase Quantity:** {quantity_label}",
                f"🧾 **Total:** ${total_cost:,}",
                f"⭐ **Required Level:** {required}",
                f"🎒 **Owned:** {owned}",
                f"**Status:** {state}",
            ]
            description = str(item.get("description", "") or "").strip()
            if description:
                details.append(f"ℹ️ {description}")
            embed.add_field(
                name=f"Selected • {selected_item.title()}",
                value="\n".join(details),
                inline=False,
            )
        else:
            visible = [
                (name, item)
                for name, item in SHOP_ITEMS.items()
                if category == "all" or _shop_section(item) == category
            ]
            affordable = sum(1 for _name, item in visible if _shop_price(item) <= wallet)
            unlocked = sum(
                1
                for _name, item in visible
                if level >= max(1, int(item.get("level_req", 1) or 1))
            )
            embed.add_field(
                name="Browse",
                value=(
                    f"**{len(visible)} items** in this view • "
                    f"**{unlocked} unlocked** • **{affordable} affordable**\n"
                    "Select an item below for price, ownership, level requirement, and description."
                ),
                inline=False,
            )
        embed.set_footer(text="Shop panel expires after 5 minutes.")
        return embed

    def resolve_shop_quantity(
        self,
        profile: dict,
        item_name: str,
        selection: str,
    ) -> int:
        clean_name = str(item_name or "").lower().strip()
        item = SHOP_ITEMS.get(clean_name)
        if item is None:
            return 1
        if str(item.get("type", "")) != "seed":
            return 1

        cost = _shop_price(item)
        if cost <= 0:
            return 1
        if str(selection or "1") == "max":
            balance = max(0, int(profile.get("grams", 0) or 0))
            return max(1, balance // cost)
        try:
            return max(1, int(selection))
        except (TypeError, ValueError):
            return 1

    async def _purchase_item(
        self,
        scope,
        user: dict,
        user_id: int,
        item_name: str,
        *,
        quantity: int = 1,
    ) -> tuple[bool, str]:
        clean_name = str(item_name or "").lower().strip()
        item = SHOP_ITEMS.get(clean_name)
        if item is None:
            return False, "❌ Item not found."
        cost = _shop_price(item)
        if cost < 0:
            return False, "❌ This item is currently unavailable."
        try:
            purchase_quantity = int(quantity)
        except (TypeError, ValueError):
            return False, "❌ Purchase quantity must be a positive whole number."
        if purchase_quantity <= 0:
            return False, "❌ Purchase quantity must be a positive whole number."
        if item.get("type") != "seed" and purchase_quantity != 1:
            return False, "❌ That item can only be purchased one at a time."
        if int(user.get("level", 1) or 1) < int(item.get("level_req", 1) or 1):
            return False, f"🔒 **{clean_name.title()}** is level locked."

        purchase_error = None
        async with self.bot.db.scope_lock(scope.scope_id):
            if (
                item.get("type") in {"equipment", "tool", "defense", "automation"}
                and inv_get(user, clean_name) > 0
            ):
                purchase_error = f"✅ You already own **{clean_name.title()}**."
            balance = max(0, int(user.get("grams", 0) or 0))
            total_cost = cost * purchase_quantity
            if purchase_error is None and balance < total_cost:
                purchase_error = f"💸 You need **${total_cost - balance:,}** more."
            new_capacity = None
            if purchase_error is None and item.get("type") == "pot_upgrade":
                try:
                    new_capacity = pot_upgrade_capacity(user, clean_name, POT_UPGRADE_LIMITS)
                except ValueError:
                    purchase_error = (
                        "🚫 You already own the maximum number of that pot upgrade."
                    )
            if purchase_error is None:
                user["grams"] = balance - total_cost
                inv_add(user, clean_name, purchase_quantity)
                if new_capacity is not None:
                    user["max_pots"] = new_capacity
                add_progress(user, "buy", purchase_quantity, user_id=int(user_id))
                check_achievements(user)
                self.bot.db.mark_profile_dirty(scope.scope_id, int(user_id))

        if purchase_error:
            return False, purchase_error
        quantity_prefix = f"{purchase_quantity}x " if purchase_quantity > 1 else ""
        return True, (
            f"✅ Bought **{quantity_prefix}{clean_name.title()}** "
            f"for **${cost * purchase_quantity:,}**."
        )


    @panel_action("sell", cog="Economy")
    async def sell(self, ctx, amount: str = "all", *, strain_name: str = None):
        scope, user = await self._profile(ctx)
        if await jail_guard(ctx, user, "sell"):
            return
        sold_log = []
        total_earnings = 0
        sale_error = None
        async with self.bot.db.scope_lock(scope.scope_id):
            # Market state is read inside the lock (audit C8): a price
            # tick landing while this sale waited for the lock is the
            # price the sale must get, not the stale pre-lock snapshot.
            world = await self.bot.db.get_world(scope.scope_id)
            market_multiplier = effective_market_multiplier(world, scope)
            district_multiplier = 1.0
            district = world.get("district", {})
            if (
                scope.multiplayer
                and district.get("owner_crew_id") == user.get("crew_id")
                and time.time() < float(district.get("expires_at", 0) or 0)
            ):
                district_multiplier = max(1.0, float(district.get("multiplier", 1.10)))
            stash = user.setdefault("flower_stash", {})
            if amount.lower() == "all":
                sale_items = [(name, max(0, int(qty))) for name, qty in list(stash.items()) if int(qty) > 0]
                if not sale_items:
                    sale_error = "🎒 Your flower stash is empty."
            else:
                if not strain_name:
                    sale_error = "❌ Usage: `/sell amount:<amount> strain_name:<strain>`"
                    sale_items = []
                else:
                    try:
                        quantity = require_positive_amount(amount)
                    except ValueError:
                        sale_error = "❌ Amount must be a positive whole number."
                        sale_items = []
                    else:
                        clean_name = strain_name.lower().strip()
                        if max(0, int(stash.get(clean_name, 0))) < quantity:
                            sale_error = f"❌ You don\'t have {quantity}g of {clean_name}."
                            sale_items = []
                        else:
                            sale_items = [(clean_name, quantity)]
            if sale_error is None:
                for name, quantity in sale_items:
                    base_value = max(0, int(GROWTH_CYCLES.get(name, {"base_value": 10}).get("base_value", 10)))
                    unit_price = max(
                        0,
                        round_half_up(
                            base_value
                            * market_multiplier
                            * strain_price_multiplier(world, name)
                            * spotlight_multiplier(name)
                            * district_multiplier
                            * prestige_multiplier(user)
                        ),
                    )
                    total_earnings += unit_price * quantity
                    stash[name] = max(0, int(stash.get(name, 0))) - quantity
                    if stash[name] <= 0:
                        stash.pop(name, None)
                    sold_log.append(f"{quantity}g {name.title()} @ ${unit_price:,}/g")
                user["grams"] = max(0, int(user.get("grams", 0))) + total_earnings
                stats = user.setdefault("stats", {})
                stats["total_earned"] = max(0, int(stats.get("total_earned", 0))) + total_earnings
                check_achievements(user)
                self.bot.db.mark_profile_dirty(scope.scope_id, ctx.author.id)
        if sale_error:
            return await ctx.send(sale_error)
        embed = discord.Embed(title="🤝 Market Sale", color=discord.Color.green())
        embed.add_field(name="Sold", value="\n".join(sold_log), inline=False)
        embed.add_field(
            name="Earnings",
            value=f"**${total_earnings:,}** (Market mood: {int(market_multiplier * 100)}% · strain prices on `/market`)",
            inline=False,
        )
        await ctx.send(embed=embed)

    @panel_action("sellconc", cog="Economy")
    async def sellconc(self, ctx, amount: str = "all", *, type_name: str = None):
        scope, user = await self._profile(ctx)
        if await jail_guard(ctx, user, "sell"):
            return
        sold_log = []
        total_earnings = 0
        sale_error = None
        async with self.bot.db.scope_lock(scope.scope_id):
            # Market state is read inside the lock (audit C8), as in sell.
            world = await self.bot.db.get_world(scope.scope_id)
            market_multiplier = effective_market_multiplier(world, scope)
            district_multiplier = 1.0
            district = world.get("district", {})
            if (
                scope.multiplayer
                and district.get("owner_crew_id") == user.get("crew_id")
                and time.time() < float(district.get("expires_at", 0) or 0)
            ):
                district_multiplier = max(1.0, float(district.get("multiplier", 1.10)))
            stash = user.setdefault("concentrates", {})
            if amount.lower() == "all":
                sale_items = [(name, max(0, int(qty))) for name, qty in list(stash.items()) if int(qty) > 0]
                if not sale_items:
                    sale_error = "🍯 No concentrates to sell."
            else:
                if not type_name:
                    sale_error = "❌ Usage: `/sellconc amount:<amount> type_name:<type>`"
                    sale_items = []
                else:
                    try:
                        quantity = require_positive_amount(amount)
                    except ValueError:
                        sale_error = "❌ Amount must be a positive whole number."
                        sale_items = []
                    else:
                        clean_name = type_name.lower().strip()
                        if max(0, int(stash.get(clean_name, 0))) < quantity:
                            sale_error = "❌ Not enough."
                            sale_items = []
                        else:
                            sale_items = [(clean_name, quantity)]
            if sale_error is None:
                for concentrate_type, quantity in sale_items:
                    conc_data = CONCENTRATE_TYPES.get(concentrate_type, {})
                    multiplier = max(0.0, float(conc_data.get("value_mult", 2.0)))
                    unit_price = concentrate_unit_value(
                        multiplier,
                        input_value=stock_input_value(user, concentrate_type, conc_data),
                        conc_data=conc_data,
                        market_multiplier=market_multiplier,
                        district_multiplier=district_multiplier,
                        prestige_multiplier_value=prestige_multiplier(user),
                    )
                    total_earnings += unit_price * quantity
                    stash[concentrate_type] = max(0, int(stash.get(concentrate_type, 0))) - quantity
                    if stash[concentrate_type] <= 0:
                        stash.pop(concentrate_type, None)
                        quality = user.get("concentrate_quality")
                        if isinstance(quality, dict):
                            quality.pop(concentrate_type, None)
                    sold_log.append(f"{quantity}g {concentrate_type.title()}")
                user["grams"] = max(0, int(user.get("grams", 0))) + total_earnings
                stats = user.setdefault("stats", {})
                stats["total_earned"] = max(0, int(stats.get("total_earned", 0))) + total_earnings
                check_achievements(user)
                self.bot.db.mark_profile_dirty(scope.scope_id, ctx.author.id)
        if sale_error:
            return await ctx.send(sale_error)
        await ctx.send(f"🍯 Sold **{', '.join(sold_log)}** for **${total_earnings:,}**.")

    async def _settle_expired_auctions(self, scope_id: int, world=None):
        world = world if world is not None else await self.bot.db.get_world(scope_id)
        auctions = world.setdefault("auctions", {})
        now = time.time()
        changed = False
        for auction_id, auction in list(auctions.items()):
            if now < float(auction.get("end_time", 0)):
                continue
            seller_id = int(auction["seller_id"])
            seller = await self.bot.db.get_profile(scope_id, seller_id)
            highest_bidder_id = auction.get("highest_bidder")
            if highest_bidder_id is None:
                inv_add(seller, auction["item_name"], 1)
            else:
                buyer_id = int(highest_bidder_id)
                buyer = await self.bot.db.get_profile(scope_id, buyer_id)
                inv_add(buyer, auction["item_name"], 1)
                seller["grams"] = max(0, int(seller.get("grams", 0))) + max(0, int(auction["current_bid"]))
                self.bot.db.mark_profile_dirty(scope_id, buyer_id)
            self.bot.db.mark_profile_dirty(scope_id, seller_id)
            del auctions[auction_id]
            changed = True
        if changed:
            self.bot.db.mark_world_dirty(scope_id)
        return changed

    @panel_action("auction", cog="Economy")
    async def auction(self, ctx):
        scope, world = await self._world(ctx)
        try:
            require_multiplayer(scope, "auction")
        except WorldModeDenied as exc:
            return await ctx.send(str(exc))
        async with self.bot.db.scope_lock(scope.scope_id):
            await self._settle_expired_auctions(scope.scope_id, world)
            auctions = dict(world.get("auctions", {}))
        if not auctions:
            return await ctx.send("🔨 **Auction House is closed.** No items listed.")
        title = "🔨 Open World Auction House" if scope.cross_server else "🔨 Auction House"
        embed = discord.Embed(title=title, color=discord.Color.dark_orange())
        now = time.time()
        for auction_id, auction in auctions.items():
            minutes, seconds = divmod(max(0, int(float(auction["end_time"]) - now)), 60)
            buyout = int(auction.get("buyout", 0))
            description = (
                f"Seller: {auction['seller_name']}\nBid: ${int(auction['current_bid']):,}\n"
                f"Buyout: {f'${buyout:,}' if buyout else 'N/A'}\nEnds in: {minutes}m {seconds}s"
            )
            embed.add_field(name=f"ID: {auction_id} | {auction['item_name']}", value=description, inline=True)
        embed.set_footer(text="Use /bid auction_id:<id> amount:<amount> or /auction list item_name:<item> start_price:<price> buyout:<buyout>")
        await ctx.send(embed=embed)

    @panel_action("auction list", cog="Economy")
    async def auction_list(self, ctx, item_name: str, start_price: int, buyout: int = 0):
        try:
            valid_start, valid_buyout = validate_auction_prices(start_price, buyout)
        except ValueError as exc:
            return await ctx.send(f"❌ {exc}.")
        scope, user = await self._profile(ctx)
        try:
            require_multiplayer(scope, "auction")
        except WorldModeDenied as exc:
            return await ctx.send(str(exc))
        world = await self.bot.db.get_world(scope.scope_id)
        clean_item = item_name.lower().strip()
        list_error = None
        auction_id = None
        async with self.bot.db.scope_lock(scope.scope_id):
            await self._settle_expired_auctions(scope.scope_id, world)
            if inv_get(user, clean_item) < 1 or not inv_take(user, clean_item, 1):
                list_error = f"❌ You don\'t have **{clean_item}**."
            else:
                auctions = world.setdefault("auctions", {})
                auction_id = str(int(world.get("auction_counter", 1000)) + 1)
                world["auction_counter"] = int(auction_id)
                auctions[auction_id] = {
                    "seller_id": ctx.author.id,
                    "seller_name": ctx.author.name,
                    "item_name": clean_item,
                    "start_price": valid_start,
                    "current_bid": valid_start,
                    "highest_bidder": None,
                    "buyout": valid_buyout,
                    "end_time": time.time() + 3600,
                }
                self.bot.db.mark_profile_dirty(scope.scope_id, ctx.author.id)
                self.bot.db.mark_world_dirty(scope.scope_id)
        if list_error:
            return await ctx.send(list_error)
        await ctx.send(f"🔨 **Listed!** {clean_item} for ${valid_start:,}. ID: `{auction_id}`")

    @panel_action("bid", cog="Economy")
    async def bid(self, ctx, auction_id: str, amount: int):
        scope, user = await self._profile(ctx)
        try:
            require_multiplayer(scope, "auction")
        except WorldModeDenied as exc:
            return await ctx.send(str(exc))
        world = await self.bot.db.get_world(scope.scope_id)
        bid_error = None
        bought_out = False
        valid_bid = 0
        async with self.bot.db.scope_lock(scope.scope_id):
            await self._settle_expired_auctions(scope.scope_id, world)
            auctions = world.setdefault("auctions", {})
            auction = auctions.get(auction_id)
            if auction is None:
                bid_error = "❌ Invalid or expired Auction ID."
            elif int(auction["seller_id"]) == ctx.author.id:
                bid_error = "❌ You can\'t bid on your own item."
            else:
                buyout = max(0, int(auction.get("buyout", 0)))
                requested = buyout if buyout and amount >= buyout else amount
                previous_bidder_id = auction.get("highest_bidder")
                try:
                    valid_bid = validate_bid_amount(
                        requested,
                        current_bid=auction["current_bid"],
                        end_time=auction["end_time"],
                        now=time.time(),
                        allow_equal=previous_bidder_id is None,
                    )
                except ValueError as exc:
                    bid_error = f"❌ {exc}."

            if bid_error is None:
                current_bid = max(0, int(auction["current_bid"]))
                bidder_balance = max(0, int(user.get("grams", 0)))
                required_funds = valid_bid - current_bid if previous_bidder_id == ctx.author.id else valid_bid
                if bidder_balance < required_funds:
                    bid_error = "💸 Insufficient funds."

            if bid_error is None:
                previous_bidder = None
                previous_id = None
                if previous_bidder_id is not None and previous_bidder_id != ctx.author.id:
                    previous_id = int(previous_bidder_id)
                    previous_bidder = await self.bot.db.get_profile(scope.scope_id, previous_id)

                bought_out = bool(buyout and valid_bid >= buyout)
                seller = None
                seller_id = None
                if bought_out:
                    seller_id = int(auction["seller_id"])
                    seller = await self.bot.db.get_profile(scope.scope_id, seller_id)

                user["grams"] = bidder_balance - required_funds
                self.bot.db.mark_profile_dirty(scope.scope_id, ctx.author.id)
                if previous_bidder is not None and previous_id is not None:
                    previous_bidder["grams"] = max(0, int(previous_bidder.get("grams", 0))) + current_bid
                    self.bot.db.mark_profile_dirty(scope.scope_id, previous_id)
                auction["current_bid"] = valid_bid
                auction["highest_bidder"] = ctx.author.id
                if bought_out:
                    inv_add(user, auction["item_name"], 1)
                    seller["grams"] = max(0, int(seller.get("grams", 0))) + valid_bid
                    self.bot.db.mark_profile_dirty(scope.scope_id, seller_id)
                    del auctions[auction_id]
                self.bot.db.mark_world_dirty(scope.scope_id)
        if bid_error:
            return await ctx.send(bid_error)
        # A placed bid moves cash immediately: flush now instead of
        # leaving it inside the periodic flush window, where an unclean
        # exit would roll the bid (and the refunded outbid) back.
        flush = getattr(self.bot.db, "flush", None)
        if callable(flush):
            await flush()
        if bought_out:
            await ctx.send(f"🔨 **BOOM!** You bought out the item for ${valid_bid:,}!")
        else:
            await ctx.send(f"✅ **Bid Placed!** You are leading with ${valid_bid:,}.")


async def setup(bot):
    await bot.add_cog(Economy(bot))
