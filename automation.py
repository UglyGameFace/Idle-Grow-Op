"""Grow Crew automation: the idle game's hands-off tier.

Owning the ``grow crew`` shop item lets the background notification loop
do the repetitive end of the grow cycle for a player: harvest plants
that are ready, replant the same strains from their seed stash, and
collect finished lab batches. It runs on the same candidate cadence as
pager notifications and mirrors the manual commands' math exactly
(shared ``calculate_harvest_outcome``, the lab collect rules, and the
plant command's seed/pot/level checks), under the scope lock.
"""
from __future__ import annotations

import random
from typing import Any

from discord.ext import commands

from panel_actions import panel_action
from responder import GameResponder
from economy_integrity import calculate_harvest_outcome, merge_concentrate_quality, require_positive_amount
from game_data import CONCENTRATE_TYPES, GROWTH_CYCLES
from persistence_context import GuildContextRequired, require_guild_id
from plant_lifecycle import (
    MAX_PLANTS_PER_ACTION,
    plant_duration_seconds,
    plant_is_ready,
    stamp_plant_ready_at,
)
from progression_core import add_progress, check_achievements, credit_xp
from utils import inv_get, inv_take, jail_left_seconds
from world_modes import effective_pot_capacity, resolve_game_scope


AUTOMATION_ITEM = "grow crew"
AUTOMATION_SETTING_KEY = "automation_enabled"


def automation_active(profile: dict) -> bool:
    """Crew owned and not switched off in the player's settings."""
    if inv_get(profile, AUTOMATION_ITEM) <= 0:
        return False
    settings = profile.get("settings")
    if isinstance(settings, dict) and settings.get(AUTOMATION_SETTING_KEY) is False:
        return False
    return True


def run_automation(
    profile: dict,
    world: dict,
    scope,
    *,
    user_id: int,
    now: float,
) -> dict[str, int]:
    """Run one automation pass over a profile. Caller holds the scope lock.

    Returns counts of what the crew did: harvested plants, replants, and
    collected concentrate grams. Mirrors the manual /harvest, /plant,
    and /collect mutations, including XP, quest progress, and stats.
    """
    result = {"harvested": 0, "replanted": 0, "collected": 0}
    if not automation_active(profile):
        return result
    if jail_left_seconds(profile) > 0:
        return result

    plants = profile.get("plants", [])
    if plants:
        ready_by_strain: dict[str, int] = {}
        for plant in plants:
            if not isinstance(plant, dict):
                continue
            strain = str(plant.get("strain", "")).strip().lower()
            if strain in GROWTH_CYCLES and plant_is_ready(profile, world, plant, now=now):
                ready_by_strain[strain] = ready_by_strain.get(strain, 0) + 1

        multiplier = 1.0
        if inv_get(profile, "led lights") > 0:
            multiplier += 0.5
        if inv_get(profile, "hydroponic") > 0:
            multiplier += 1.0
        outcome = calculate_harvest_outcome(
            plants,
            now=now,
            strain_configs=GROWTH_CYCLES,
            grow_time_for_plant=lambda plant: plant_duration_seconds(profile, world, plant),
            yield_multiplier=multiplier,
            randint=random.randint,
        )
        if outcome["harvested_count"]:
            profile["plants"] = outcome["remaining_plants"]
            stash = profile.setdefault("flower_stash", {})
            for strain, amount in outcome["flower_by_strain"].items():
                stash[strain] = max(0, int(stash.get(strain, 0))) + max(0, int(amount))
            stats = profile.setdefault("stats", {})
            stats["harvested"] = max(0, int(stats.get("harvested", 0))) + outcome["harvested_count"]
            credit_xp(profile, outcome["total_xp"])
            add_progress(profile, "harvest", outcome["harvested_count"], user_id=user_id)
            result["harvested"] = outcome["harvested_count"]
            result["replanted"] = _replant_harvested(
                profile, world, scope, ready_by_strain, now=now
            )
            if result["replanted"]:
                add_progress(profile, "plant", result["replanted"], user_id=user_id)

    queue = profile.get("processing_queue", [])
    if queue:
        remaining: list[Any] = []
        collected: dict[str, int] = {}
        quality_additions: list = []
        for item in queue:
            if not isinstance(item, dict) or float(item.get("finish_time", now + 1)) > now:
                remaining.append(item)
                continue
            c_type = str(item.get("type", "")).strip().lower()
            try:
                qty = require_positive_amount(item.get("amount", 0))
            except ValueError:
                remaining.append(item)
                continue
            if c_type not in CONCENTRATE_TYPES:
                remaining.append(item)
                continue
            collected[c_type] = collected.get(c_type, 0) + qty
            quality_additions.append((c_type, qty, item.get("flower_sources")))
        if collected:
            profile["processing_queue"] = remaining
            merge_concentrate_quality(profile, quality_additions)
            concentrates = profile.setdefault("concentrates", {})
            for c_type, qty in collected.items():
                concentrates[c_type] = max(0, int(concentrates.get(c_type, 0))) + qty
            stats = profile.setdefault("stats", {})
            total = sum(collected.values())
            stats["concentrate_made"] = max(0, int(stats.get("concentrate_made", 0))) + total
            add_progress(profile, "collect_dabs", total, user_id=user_id)
            result["collected"] = total

    if any(result.values()):
        check_achievements(profile)
    return result


def _replant_harvested(profile: dict, world: dict, scope, ready_by_strain: dict, *, now: float) -> int:
    """Replant harvested strains from owned seeds, plant-command rules."""
    level = max(1, int(profile.get("level", 1) or 1))
    free_slots = max(0, effective_pot_capacity(profile, scope) - len(profile.get("plants", [])))
    planted = 0
    for strain in sorted(ready_by_strain):
        if planted >= MAX_PLANTS_PER_ACTION or free_slots <= 0:
            break
        config = GROWTH_CYCLES.get(strain, {})
        if level < int(config.get("level_req", 1)):
            continue
        seed_name = f"{strain} seed"
        for _ in range(min(ready_by_strain[strain], free_slots, MAX_PLANTS_PER_ACTION - planted)):
            if not inv_take(profile, seed_name, 1):
                break
            new_plant = {"strain": strain}
            stamp_plant_ready_at(profile, world, new_plant, planted_at=now)
            profile["plants"].append(new_plant)
            free_slots -= 1
            planted += 1
    return planted


class Automation(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_check(self, ctx):
        try:
            require_guild_id(ctx)
        except GuildContextRequired as exc:
            await ctx.send(f"❌ {exc}.")
            return False
        return True

    @commands.hybrid_command(name="automation")
    @panel_action("automation", cog="Automation")
    async def automation(self, ctx, mode: str = "status"):
        """Check or toggle your Grow Crew automation (on/off/status)."""
        ctx = GameResponder.from_context(ctx)
        guild_id = require_guild_id(ctx)
        scope = await resolve_game_scope(self.bot.db, guild_id, ctx.author.id)
        action = str(mode or "status").strip().lower()
        if action not in {"status", "on", "off"}:
            return await ctx.send("❌ Usage: `/automation mode:<status|on|off>`")

        message = None
        async with self.bot.db.scope_lock(scope.scope_id):
            profile = await self.bot.db.get_profile(scope.scope_id, ctx.author.id)
            owned = inv_get(profile, AUTOMATION_ITEM) > 0
            if action in {"on", "off"}:
                if not owned:
                    message = (
                        "❌ You don't own a **Grow Crew** yet. Buy one in the shop "
                        "(`/idle` → Market) and your crew will harvest, replant, "
                        "and collect lab batches while you're away."
                    )
                else:
                    settings = profile.setdefault("settings", {})
                    settings[AUTOMATION_SETTING_KEY] = action == "on"
                    self.bot.db.mark_profile_dirty(scope.scope_id, ctx.author.id)
                    message = (
                        "🤖 Grow Crew automation is now **ON**. Your crew will harvest ready "
                        "plants, replant the same strains from your seeds, and collect "
                        "finished lab batches."
                        if action == "on"
                        else "🤖 Grow Crew automation is now **OFF**. Your crew will wait for your orders."
                    )
            else:
                if not owned:
                    message = (
                        "🤖 **Grow Crew:** not hired. Buy a Grow Crew in the shop and it will "
                        "harvest ready plants, replant the same strains from your seeds, and "
                        "collect finished lab batches while you're away."
                    )
                elif automation_active(profile):
                    message = "🤖 **Grow Crew:** hired and **working** — harvesting, replanting, and collecting as things finish."
                else:
                    message = "🤖 **Grow Crew:** hired but switched **off**. Use `/automation mode:on` to put them back to work."
        await ctx.send(message)


async def setup(bot):
    await bot.add_cog(Automation(bot))
