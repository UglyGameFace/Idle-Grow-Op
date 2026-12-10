import discord
from discord.ext import commands
from panel_actions import panel_action
from responder import GameResponder

from casino_contracts import blackjack_escrow_amount
from persistence_context import GuildContextRequired, require_guild_id
from game_data import GROWTH_CYCLES
from seasons import next_season, season_at, season_goal_progress
from progression_core import (
    PRESTIGE_REQUIRED_LEVEL,
    check_achievements,
    claim_daily,
    ensure_daily_quests,
    ensure_progression,
    prestige_eligible,
    prestige_level,
    prestige_multiplier,
    xp_needed_for_level,
)
from progression_data import ACHIEVEMENTS
from scoped_database import prestige_gameplay_profile
from utils import has_item, jail_left_seconds
from world_modes import resolve_game_scope


def _prestige_refusal(profile) -> str | None:
    """Why this profile cannot prestige right now, or None when it can."""
    level = max(1, int(profile.get("level", 1) or 1))
    if not prestige_eligible(profile):
        return (
            f"🔒 You need to reach **level {PRESTIGE_REQUIRED_LEVEL}** to prestige. "
            f"You're level **{level}**."
        )
    if jail_left_seconds(profile) > 0:
        return "🚔 You can't prestige while you're jailed."
    if blackjack_escrow_amount(profile) is not None:
        return "🃏 Finish your active blackjack hand first — your bet is being held in escrow."
    return None


class PrestigeConfirmView(discord.ui.View):
    """Owner-only confirmation for the destructive prestige reset."""

    def __init__(self, cog, scope_id: int, owner_id: int) -> None:
        super().__init__(timeout=60)
        self.cog = cog
        self.scope_id = int(scope_id)
        self.owner_id = int(owner_id)
        self.message = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "❌ This confirmation belongs to another player.",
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

    @discord.ui.button(label="Prestige — reset my save", style=discord.ButtonStyle.danger, emoji="⭐")
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog._apply_prestige(interaction, self)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(
            content="Prestige cancelled — your save is untouched.",
            embed=None,
            view=self,
        )
        self.stop()


class Progression(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_check(self, ctx):
        try:
            require_guild_id(ctx)
        except GuildContextRequired as exc:
            await ctx.send(f"❌ {exc}.")
            return False
        return True

    async def _profile(self, ctx):
        guild_id = require_guild_id(ctx)
        scope = await resolve_game_scope(self.bot.db, guild_id, ctx.author.id)
        profile = await self.bot.db.get_profile(scope.scope_id, ctx.author.id)
        return scope, profile

    async def _claim_daily(self, ctx):
        scope, profile = await self._profile(ctx)
        async with self.bot.db.scope_lock(scope.scope_id):
            result = claim_daily(
                profile,
                user_id=ctx.author.id,
                reward_multiplier=1.20 if has_item(profile, "pager") else 1.0,
            )
            if result["ok"]:
                check_achievements(profile)
                self.bot.db.mark_profile_dirty(scope.scope_id, ctx.author.id)

        if result["ok"]:
            # A claim is high-value state: flush now instead of leaving it
            # inside the periodic flush window, where an unclean exit
            # would resurrect the unclaimed daily.
            flush = getattr(self.bot.db, "flush", None)
            if callable(flush):
                await flush()

        if result["already"]:
            return await ctx.send("⏳ You already claimed today's grow reward.")

        embed = discord.Embed(title="🌿 Daily Grow Reward", color=discord.Color.green())
        embed.add_field(name="Cash", value=f"${result['cash']:,}", inline=True)
        embed.add_field(name="XP", value=f"{result['xp']:,}", inline=True)
        embed.add_field(name="Streak", value=f"{result['streak']} day(s)", inline=True)
        await ctx.send(embed=embed)

    @panel_action("growdaily", cog="Progression")
    async def growdaily(self, ctx):
        """Claim the server-local daily grow reward."""
        ctx = GameResponder.from_context(ctx)
        await self._claim_daily(ctx)

    @panel_action("growquests", cog="Progression")
    async def growquests(self, ctx):
        scope, profile = await self._profile(ctx)
        async with self.bot.db.scope_lock(scope.scope_id):
            refreshed = ensure_daily_quests(profile, user_id=ctx.author.id)
            if refreshed:
                self.bot.db.mark_profile_dirty(scope.scope_id, ctx.author.id)
            quests = [dict(item) for item in profile.get("daily_quests", []) if isinstance(item, dict)]

        lines = []
        for quest in quests:
            progress = max(0, int(quest.get("progress", 0)))
            target = max(1, int(quest.get("target", 1)))
            marker = "✅" if quest.get("completed") else "▫️"
            lines.append(
                f"{marker} **{quest.get('name', 'Daily Quest')}**\n"
                f"{quest.get('desc', '')}\n"
                f"Progress: **{progress:,}/{target:,}** • "
                f"Reward: **${int(quest.get('reward_cash', 0)):,} + {int(quest.get('reward_xp', 0)):,} XP**"
            )

        embed = discord.Embed(
            title="📜 Daily Grow Quests",
            description="\n\n".join(lines) or "No quests are available.",
            color=discord.Color.blurple(),
        )
        await ctx.send(embed=embed)

    @panel_action("growachievements", cog="Progression")
    async def growachievements(self, ctx):
        scope, profile = await self._profile(ctx)
        async with self.bot.db.scope_lock(scope.scope_id):
            ensure_progression(profile)
            newly_unlocked = check_achievements(profile)
            if newly_unlocked:
                self.bot.db.mark_profile_dirty(scope.scope_id, ctx.author.id)
            owned = set(profile.get("achievements", []))

        lines = []
        for achievement_id, achievement in ACHIEVEMENTS.items():
            current, target = achievement.progress(profile)
            if achievement_id in owned:
                lines.append(f"✅ **{achievement.name}** — completed")
            else:
                lines.append(
                    f"▫️ **{achievement.name}** — {min(current, target):,}/{target:,}\n"
                    f"{achievement.desc}"
                )

        embed = discord.Embed(
            title=f"🏆 {ctx.author.display_name}'s Achievements",
            description="\n\n".join(lines)[:4000] or "No achievements configured.",
            color=discord.Color.gold(),
        )
        embed.set_footer(text=f"Unlocked: {len(owned)}/{len(ACHIEVEMENTS)}")
        await ctx.send(embed=embed)

    async def _apply_prestige(self, interaction: discord.Interaction, view: PrestigeConfirmView) -> None:
        # Defer first: the profile read and reset below are database work
        # and must not sit inside the interaction response window. The
        # result is applied with edit_original_response afterwards.
        await interaction.response.defer()
        new_prestige = None
        refusal = None
        async with self.bot.db.scope_lock(view.scope_id):
            profile = await self.bot.db.get_profile(view.scope_id, view.owner_id)
            refusal = _prestige_refusal(profile)
            if refusal is None:
                prestige_gameplay_profile(profile)
                check_achievements(profile)
                self.bot.db.mark_profile_dirty(view.scope_id, view.owner_id)
                new_prestige = prestige_level(profile)

        for child in view.children:
            child.disabled = True
        view.stop()
        if refusal is not None:
            await interaction.edit_original_response(content=refusal, embed=None, view=view)
            return
        bonus = int(round((prestige_multiplier({"prestige": new_prestige}) - 1) * 100))
        embed = discord.Embed(
            title="⭐ Prestige!",
            description=(
                f"Your save has been reset and you are now **Prestige {new_prestige}**.\n"
                f"Permanent bonus: **+{bonus}%** on flower sell prices and lab values, "
                "plus stronger crime payouts — and it grows with every prestige.\n"
                "Your achievements, stats, crew, daily streak, and settings were kept."
            ),
            color=discord.Color.purple(),
        )
        await interaction.edit_original_response(content=None, embed=embed, view=view)

    @panel_action("prestige", cog="Progression")
    async def prestige(self, ctx):
        """Reset your save for a permanent prestige bonus (level 50+)."""
        ctx = GameResponder.from_context(ctx)
        scope, profile = await self._profile(ctx)
        current = prestige_level(profile)
        bonus = int(round((prestige_multiplier(profile) - 1) * 100))
        embed = discord.Embed(title="⭐ Prestige", color=discord.Color.purple())
        embed.add_field(
            name="Your Prestige",
            value=f"**{current}** — currently **+{bonus}%** sell & lab value",
            inline=False,
        )
        refusal = _prestige_refusal(profile)
        if refusal is not None:
            embed.description = refusal
            await ctx.send(embed=embed)
            return
        next_bonus = int(round((prestige_multiplier({"prestige": current + 1}) - 1) * 100))
        embed.description = (
            "**Prestige resets your save** — cash, plants, items, stash, pots, and level "
            "go back to a fresh start.\n"
            "**You keep:** achievements, lifetime stats, your crew, your daily streak, "
            "and your settings.\n"
            f"**You gain:** Prestige {current + 1} — a permanent **+{next_bonus}%** "
            "on sell prices and lab values, plus stronger crime payouts.\n"
            "♾️ **Prestige has no cap.** It stacks forever — there is always another run."
        )
        view = PrestigeConfirmView(self, scope.scope_id, ctx.author.id)
        message = await ctx.send(embed=embed, view=view)
        view.message = message

    @panel_action("season", cog="Progression")
    async def season(self, ctx):
        """Show the active season, its spotlight strain, and your season goals."""
        ctx = GameResponder.from_context(ctx)
        _, profile = await self._profile(ctx)
        active = season_at()
        if active is None:
            upcoming, starts_on = next_season()
            display = GROWTH_CYCLES.get(upcoming.spotlight_strain, {}).get(
                "display_name", upcoming.spotlight_strain.title()
            )
            embed = discord.Embed(
                title="🗓️ No Season Running",
                description=(
                    f"Next up: {upcoming.emoji} **{upcoming.name}** starts **{starts_on.isoformat()}** "
                    f"— {display} will sell for **+25%** while it runs."
                ),
                color=discord.Color.blurple(),
            )
            return await ctx.send(embed=embed)
        season, instance_key, ends_on = active
        display = GROWTH_CYCLES.get(season.spotlight_strain, {}).get(
            "display_name", season.spotlight_strain.title()
        )
        embed = discord.Embed(
            title=f"{season.emoji} {season.name}",
            description=(
                f"{season.tagline}\n"
                f"**Spotlight:** {display} sells for **+25%** until **{ends_on.isoformat()}**."
            ),
            color=discord.Color.gold(),
        )
        for goal, progress, done in season_goal_progress(profile, season, instance_key):
            mark = "✅" if done else "▫️"
            shown = min(progress, goal.target)
            embed.add_field(
                name=f"{mark} {goal.label}",
                value=f"**{shown:,}/{goal.target:,}** · Reward: ${goal.reward_cash:,} + {goal.reward_xp:,} XP",
                inline=False,
            )
        embed.set_footer(text="Season goals reset every year — a returning season can be earned again.")
        return await ctx.send(embed=embed)

    @panel_action("growlevel", cog="Progression")
    async def growlevel(self, ctx):
        _, profile = await self._profile(ctx)
        level = max(1, int(profile.get("level", 1)))
        xp = max(0, int(profile.get("xp", 0)))
        next_level_xp = xp_needed_for_level(level)
        embed = discord.Embed(title=f"📈 {ctx.author.display_name}'s Progress", color=discord.Color.green())
        embed.add_field(name="Level", value=f"**{level:,}**", inline=True)
        embed.add_field(name="XP", value=f"**{xp:,}/{next_level_xp:,}**", inline=True)
        embed.add_field(name="Prestige", value=f"**{max(0, int(profile.get('prestige', 0))):,}**", inline=True)
        embed.set_footer(text="♾️ No finish line — levels and prestige stack without limit.")
        await ctx.send(embed=embed)


async def setup(bot):
    await bot.add_cog(Progression(bot))
