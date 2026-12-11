import logging
import random
import time

import discord
from discord.ext import commands, tasks

from automation import automation_active, run_automation
from guild_config import ANNOUNCEMENT_CHANNEL_KEY, GAME_CHANNEL_KEY, WORLD_SETTINGS_KEY
from health_alerts import LoopHealthMonitor
from market_core import advance_strain_prices
from seasons import season_at
from plant_lifecycle import plant_is_ready
from notification_preferences import (
    ANNOUNCEMENT_ROLE_KEY,
    NOTIFICATION_CATEGORIES_KEY,
    build_announcement_delivery,
    normalize_notification_preferences,
)
from game_data import (
    GROWTH_CYCLES,
    SPECIAL_EVENTS,
    WEATHER_TYPES,
)
from world_modes import (
    OPEN_WORLD_SCOPE_ID,
    normalize_world_mode_config,
    policy_allows_open_world,
    policy_uses_local_world,
    resolve_game_scope,
)


MAJOR_MARKET_CHANGE = 0.20
MARKET_CHANGE_EPSILON = 1e-9

# World cycle catch-up (audit D13): the game_cycle loop visits every
# 15 minutes and each world records its last advance in
# ``last_cycle_at``. A visit applies the cycles the world missed while
# the bot was down, clamped to WORLD_CATCH_UP_MAX_STEPS (24 hours of
# cycles) so a long outage cannot walk prices/weather arbitrarily far
# in a single boot.
WORLD_CYCLE_INTERVAL_SECONDS = 15 * 60
WORLD_CATCH_UP_MAX_STEPS = 96
# A world that advanced less than this long ago sits the visit out:
# the loop also fires once immediately at boot, and a restart landing
# just after a scheduled cycle must not advance the world twice (the
# 2026-11-21 double announcement). The catch-up computation below
# subsumes this guard — inside the window the world is owed 0 steps.
WORLD_CYCLE_GUARD_SECONDS = 12 * 60

logger = logging.getLogger(__name__)


class _WorldGuildProxy:
    """Use one Discord guild for routing while exposing a shared game scope ID."""

    def __init__(self, primary_guild, scope_id: int, member_guilds) -> None:
        self._primary_guild = primary_guild
        self.id = int(scope_id)
        self.source_guild_id = int(primary_guild.id)
        self.member_guilds = tuple(member_guilds)

    def __getattr__(self, name):
        return getattr(self._primary_guild, name)

    def get_member(self, user_id: int):
        resolved_user_id = int(user_id)
        for guild in self.member_guilds:
            member = guild.get_member(resolved_user_id)
            if member is not None:
                return member
        return None

    async def resolve_player_scope(self, database, user_id: int):
        """Return the shared scope only when the player actively uses it somewhere."""
        resolved_user_id = int(user_id)
        for guild in self.member_guilds:
            if guild.get_member(resolved_user_id) is None:
                continue
            scope = await resolve_game_scope(database, guild.id, resolved_user_id)
            if scope.scope_id == self.id:
                return scope
        return None


class Tasks(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._health = LoopHealthMonitor()

    async def _note_loop_result(self, loop_name: str, ok: bool) -> None:
        """Record a loop outcome; DM the bot owner when failures persist.

        Alert delivery itself is best-effort: a closed DM or a Discord
        hiccup must never break the loop it is reporting on.
        """
        if not self._health.record(loop_name, ok):
            return
        failures = self._health.consecutive_failures(loop_name)
        try:
            info = await self.bot.application_info()
            owner = getattr(info, "owner", None)
            if owner is None:
                return
            await owner.send(
                f"⚠️ **Stoney Baloney health alert:** the `{loop_name}` background loop "
                f"has failed **{failures} times in a row**. The bot is still online and "
                "the loop keeps retrying on its normal schedule, but something needs a "
                "look — the details are in the bot's error logs."
            )
        except Exception:
            logger.exception("Failed to deliver owner health alert for %s", loop_name)

    async def cog_load(self):
        """Start scheduled loops through discord.py's native cog lifecycle."""
        self.game_cycle.start()
        self.notification_check.start()
        self.status_cycle.start()
        self.data_snapshot.start()

    def cog_unload(self):
        self.game_cycle.cancel()
        self.notification_check.cancel()
        self.status_cycle.cancel()
        self.data_snapshot.cancel()

    async def _active_cycle_guilds(self):
        """Return local worlds plus servers participating in the shared world."""
        local_guilds = []
        open_world_guilds = []
        for guild in tuple(self.bot.guilds):
            try:
                world = await self.bot.db.get_world(guild.id)
                config = normalize_world_mode_config(world)
                policy = config["policy"]
            except Exception as exc:
                logger.warning("World mode lookup failed for guild %s: %s", guild.id, exc)
                continue
            if policy_uses_local_world(policy):
                local_guilds.append(guild)
            if policy_allows_open_world(policy):
                open_world_guilds.append(guild)
        return local_guilds, open_world_guilds

    async def _open_world_notification_guild(self, guilds):
        """Choose one participating guild with a usable announcement route."""
        for guild in guilds:
            if await self._configured_announcement_channel(guild) is not None:
                return guild
        return guilds[0] if guilds else None

    async def _sync_open_world_routing(self, guild) -> None:
        """Keep only the selected guild's channel route in the shared world record."""
        if guild is None:
            return
        async with self.bot.db.locked_scopes(guild.id, OPEN_WORLD_SCOPE_ID):
            local_world = await self.bot.db.get_world(guild.id)
            shared_world = await self.bot.db.get_world(OPEN_WORLD_SCOPE_ID)
            local_settings = local_world.get(WORLD_SETTINGS_KEY, {}) if isinstance(local_world, dict) else {}
            shared_settings = shared_world.setdefault(WORLD_SETTINGS_KEY, {})
            changed = False
            for key in (ANNOUNCEMENT_CHANNEL_KEY, GAME_CHANNEL_KEY, ANNOUNCEMENT_ROLE_KEY):
                value = local_settings.get(key)
                if value:
                    normalized = int(value)
                    if shared_settings.get(key) != normalized:
                        shared_settings[key] = normalized
                        changed = True
                elif key in shared_settings:
                    shared_settings.pop(key, None)
                    changed = True
            if changed:
                self.bot.db.mark_world_dirty(OPEN_WORLD_SCOPE_ID)

    @tasks.loop(minutes=15)
    async def game_cycle(self):
        """Advance every active local world and the shared Open World once."""
        try:
            await self._game_cycle_once()
        except Exception:
            logger.exception("Scheduled game cycle failed; the next iteration will still run")
            await self._note_loop_result("game_cycle", False)
        else:
            await self._note_loop_result("game_cycle", True)

    async def _game_cycle_once(self):
        local_guilds, open_world_guilds = await self._active_cycle_guilds()
        cycle_guilds = list(local_guilds)
        if open_world_guilds:
            routing_guild = await self._open_world_notification_guild(open_world_guilds)
            if routing_guild is not None:
                try:
                    await self._sync_open_world_routing(routing_guild)
                except Exception:
                    logger.exception(
                        "Open World routing sync failed for game cycle; local worlds will continue"
                    )
                else:
                    cycle_guilds.append(
                        _WorldGuildProxy(
                            routing_guild,
                            OPEN_WORLD_SCOPE_ID,
                            open_world_guilds,
                        )
                    )
        await self._run_game_cycle_for(cycle_guilds)

    async def _run_game_cycle_for(self, guilds):
        economy = self.bot.get_cog("Economy")
        if economy is None:
            raise RuntimeError("Economy cog is required for auction settlement")

        updated_worlds = 0
        for guild in guilds:
            scope_id = int(guild.id)
            announcement = None
            try:
                async with self.bot.db.scope_lock(scope_id):
                    world = await self.bot.db.get_world(scope_id)
                    before = self._world_announcement_snapshot(world)
                    auction_changed = await economy._settle_expired_auctions(scope_id, world)
                    world_changed = self._advance_world(world)
                    if world_changed:
                        self.bot.db.mark_world_dirty(scope_id)
                        announcement = self._build_world_announcement(before, world)
                    if auction_changed or world_changed:
                        updated_worlds += 1
            except Exception as exc:
                logger.warning("World cycle failed for scope %s: %s", scope_id, exc)
                continue

            if announcement is not None:
                await self._send_world_announcement(guild, announcement)

        if updated_worlds:
            logger.info("🌍 Updated %s active world scope(s)", updated_worlds)

    @staticmethod
    def _world_announcement_snapshot(world: dict) -> dict:
        return {
            "event": dict(world.get("event") or {}),
            "weather": world.get("weather"),
            "market_multiplier": float(world.get("market_multiplier", 1.0)),
            "season_key": str(world.get("season_key") or ""),
        }

    @staticmethod
    def _build_world_announcement(before: dict, world: dict) -> discord.Embed | None:
        previous_event = before.get("event") or {}
        current_event = world.get("event") or {}
        previous_multiplier = float(before.get("market_multiplier", 1.0))
        current_multiplier = float(world.get("market_multiplier", 1.0))
        delta = current_multiplier - previous_multiplier

        if not previous_event and current_event:
            return discord.Embed(
                title="🚨 Special World Event Started",
                description=(
                    f"**{current_event.get('name', 'Unknown Event')}** is now active.\n"
                    f"Market multiplier: **{current_multiplier:.2f}x**"
                ),
                color=discord.Color.gold(),
            )

        if previous_event and not current_event:
            return discord.Embed(
                title="✅ Special World Event Ended",
                description=(
                    f"**{previous_event.get('name', 'The event')}** has ended.\n"
                    f"The market is now **{current_multiplier:.2f}x**."
                ),
                color=discord.Color.green(),
            )

        new_season_key = str(world.get("season_key") or "")
        if new_season_key and new_season_key != str(before.get("season_key") or ""):
            active = season_at()
            if active is not None and active[1] == new_season_key:
                season, _key, ends_on = active
                spotlight_display = GROWTH_CYCLES.get(season.spotlight_strain, {}).get(
                    "display_name", season.spotlight_strain.title()
                )
                return discord.Embed(
                    title=f"{season.emoji} A New Season Has Begun",
                    description=(
                        f"**{season.name}** is on. {season.tagline}\n"
                        f"**{spotlight_display}** sells for **+25%** until **{ends_on.isoformat()}**.\n"
                        "Season goals and rewards: `/season`"
                    ),
                    color=discord.Color.gold(),
                )

        mover = world.get("last_market_mover") or {}
        if mover:
            strain_key = str(mover.get("strain", ""))
            display = GROWTH_CYCLES.get(strain_key, {}).get(
                "display_name", strain_key.title()
            )
            surged = float(mover.get("to", 1.0)) > float(mover.get("from", 1.0))
            return discord.Embed(
                title=f"{'📈 Strain Surge' if surged else '📉 Strain Crash'}",
                description=(
                    f"**{display}** {'surged' if surged else 'crashed'} from "
                    f"**{float(mover.get('from', 1.0)):.2f}x** to "
                    f"**{float(mover.get('to', 1.0)):.2f}x** street price.\n"
                    f"Check the full board with `/market`."
                ),
                color=discord.Color.green() if surged else discord.Color.red(),
            )

        if abs(delta) + MARKET_CHANGE_EPSILON < MAJOR_MARKET_CHANGE:
            return None

        direction = "surged" if delta > 0 else "dropped"
        icon = "📈" if delta > 0 else "📉"
        color = discord.Color.green() if delta > 0 else discord.Color.red()
        return discord.Embed(
            title=f"{icon} Market {direction.title()}",
            description=(
                f"The market {direction} from **{previous_multiplier:.2f}x** "
                f"to **{current_multiplier:.2f}x**.\n"
                f"Weather: **{world.get('weather', 'Unknown')}**"
            ),
            color=color,
        )

    async def _configured_announcement_channel(
        self,
        guild,
    ) -> discord.TextChannel | None:
        try:
            world = await self.bot.db.get_world(guild.id)
        except Exception as exc:
            logger.warning("Announcement configuration lookup failed for %s: %s", guild.id, exc)
            return None

        settings = world.get(WORLD_SETTINGS_KEY, {})
        announcement_id = settings.get(ANNOUNCEMENT_CHANNEL_KEY)
        channel_id = announcement_id or settings.get(GAME_CHANNEL_KEY)
        if not channel_id:
            return None

        channel = guild.get_channel(int(channel_id))
        if not isinstance(channel, discord.TextChannel) or guild.me is None:
            return None
        permissions = channel.permissions_for(guild.me)
        if not (permissions.view_channel and permissions.send_messages and permissions.embed_links):
            return None
        return channel

    async def _send_world_announcement(
        self,
        guild,
        embed: discord.Embed,
    ) -> None:
        channel = await self._configured_announcement_channel(guild)
        if channel is None:
            return
        role_id = None
        try:
            world = await self.bot.db.get_world(guild.id)
            role_id = world.get(WORLD_SETTINGS_KEY, {}).get(ANNOUNCEMENT_ROLE_KEY)
        except Exception as exc:
            logger.warning("Announcement role lookup failed for scope %s: %s", guild.id, exc)

        content, allowed_mentions = build_announcement_delivery(guild, role_id)
        try:
            await channel.send(
                content=content,
                embed=embed,
                allowed_mentions=allowed_mentions,
            )
        except discord.HTTPException as exc:
            logger.warning("World announcement failed for scope %s: %s", guild.id, exc)

    @staticmethod
    def _catch_up_steps(last_cycle: float, now: float) -> int:
        """World steps owed for the time since the last advance (D13).

        One step per elapsed 15-minute cycle, clamped to
        WORLD_CATCH_UP_MAX_STEPS (24 hours of cycles). A world with no
        stamp advances once and initialises it; a stamp in the future
        (clock skew/corruption) advances once and the caller re-stamps
        to ``now``, repairing it. Inside the cadence-guard window the
        world is owed 0 steps, so a restart landing just after a
        scheduled cycle cannot advance it twice.
        """
        if last_cycle <= 0:
            return 1
        elapsed = now - last_cycle
        if elapsed < 0:
            return 1
        if elapsed < WORLD_CYCLE_GUARD_SECONDS:
            return 0
        return min(
            WORLD_CATCH_UP_MAX_STEPS,
            max(1, int(elapsed // WORLD_CYCLE_INTERVAL_SECONDS)),
        )

    @staticmethod
    def _advance_world(world: dict, now: float | None = None) -> bool:
        """Apply the world steps owed since ``last_cycle_at`` (D13).

        The world used to advance exactly one step per cycle visit no
        matter how long the bot had been down, so a week offline was
        indistinguishable from 15 minutes. A visit now applies the
        clamped catch-up count from :meth:`_catch_up_steps` and
        re-stamps ``last_cycle_at`` to ``now``. Player progress needs
        no catch-up (planting is timestamp-based); the cap exists so
        the price/weather random walk cannot drift arbitrarily far in
        one boot. Every step mutates the in-memory world only — the
        caller marks it dirty once, so a catch-up persists in a
        single write, never one write per step.
        """
        if now is None:
            now = time.time()
        last_cycle = float(world.get("last_cycle_at", 0) or 0)
        steps = Tasks._catch_up_steps(last_cycle, now)
        if steps <= 0:
            return False
        for index in range(steps):
            # Intermediate steps run at their virtual cycle times so
            # event expiries elapse as they would have live; the
            # final step runs at the real now.
            if index == steps - 1:
                step_now = now
            else:
                step_now = last_cycle + (index + 1) * WORLD_CYCLE_INTERVAL_SECONDS
            Tasks._advance_world_step(world, step_now)
        world["last_cycle_at"] = now
        return True

    @staticmethod
    def _advance_world_step(world: dict, now: float) -> None:
        """One world step at ``now``: season, event, weather, prices."""
        active = season_at()
        season_key = active[1] if active is not None else ""
        if world.get("season_key") != season_key:
            world["season_key"] = season_key
        current_event = world.get("event")

        if current_event:
            event_data = SPECIAL_EVENTS.get(current_event.get("id"))
            if not event_data or now > float(current_event.get("expires", 0)):
                world["event"] = None
                world["last_event"] = now
                world["market_multiplier"] = 1.0
            else:
                return

        if random.random() < 0.05:
            event_id = random.choice(list(SPECIAL_EVENTS.keys()))
            event_data = SPECIAL_EVENTS[event_id]
            world["event"] = {
                "id": event_id,
                "expires": now + event_data["duration"],
                "name": event_data["name"],
            }
            if event_data["effect"] == "market_multiplier":
                world["market_multiplier"] = float(event_data["multiplier"])
            return

        weather_names = list(WEATHER_TYPES.keys())
        weights = [40] + [10] * (len(weather_names) - 1)
        new_weather = random.choices(weather_names, weights=weights, k=1)[0]
        fluctuation = random.uniform(0.95, 1.05)
        weather_price_modifier = WEATHER_TYPES.get(new_weather, {}).get("price", 1.0)

        # The district bonus is NOT baked in here: it belongs to the
        # owning crew only and the sell paths already apply it per
        # player. Baking it in paid it to everyone in the world — and
        # twice to the owning crew.
        new_multiplier = max(
            0.5,
            min(3.0, fluctuation * weather_price_modifier),
        )
        advance_strain_prices(world)
        world["weather"] = new_weather
        world["market_multiplier"] = new_multiplier
        history = world.setdefault("market_history", [])
        history.append({"t": int(now), "m": round(new_multiplier, 2)})
        if len(history) > 24:
            del history[:-24]

    @game_cycle.before_loop
    async def before_game_cycle(self):
        await self.bot.wait_until_ready()

    @game_cycle.error
    async def game_cycle_error(self, error: Exception) -> None:
        # A loop only reaches its error handler when it has terminated —
        # its body can no longer report its own result, so report here.
        logger.error("game_cycle loop terminated: %s", error)
        await self._note_loop_result("game_cycle", False)

    @tasks.loop(minutes=2)
    async def notification_check(self):
        """Check active local saves and the shared Open World once each."""
        try:
            await self._notification_check_once()
        except Exception:
            logger.exception(
                "Scheduled notification check failed; the next iteration will still run"
            )
            await self._note_loop_result("notification_check", False)
        else:
            await self._note_loop_result("notification_check", True)

    async def _notification_check_once(self):
        local_guilds, open_world_guilds = await self._active_cycle_guilds()
        notification_guilds = list(local_guilds)
        if open_world_guilds:
            routing_guild = await self._open_world_notification_guild(open_world_guilds)
            if routing_guild is not None:
                try:
                    await self._sync_open_world_routing(routing_guild)
                except Exception:
                    logger.exception(
                        "Open World routing sync failed for notifications; local saves will continue"
                    )
                else:
                    notification_guilds.append(
                        _WorldGuildProxy(
                            routing_guild,
                            OPEN_WORLD_SCOPE_ID,
                            open_world_guilds,
                        )
                    )
        await self._run_notification_check_for(notification_guilds)

    async def _run_notification_check_for(self, guilds):
        now = time.time()
        guild_by_scope = {int(guild.id): guild for guild in guilds}
        if not guild_by_scope:
            return

        try:
            candidates = await self.bot.db.list_notification_candidates(
                tuple(guild_by_scope)
            )
        except Exception as exc:
            logger.exception("Batched notification candidate query failed: %s", exc)
            return

        worlds: dict[int, dict] = {}
        for scope_id, user_id in candidates:
            resolved_scope_id = int(scope_id)
            guild = guild_by_scope.get(resolved_scope_id)
            if guild is None:
                continue
            guild_id = int(getattr(guild, "source_guild_id", guild.id))
            resolved_user_id = int(user_id)
            try:
                if hasattr(guild, "resolve_player_scope"):
                    scope = await guild.resolve_player_scope(self.bot.db, resolved_user_id)
                    if scope is None or scope.scope_id != guild.id:
                        continue
                else:
                    scope = await resolve_game_scope(
                        self.bot.db,
                        guild_id,
                        resolved_user_id,
                    )
                    if scope.scope_id != guild_id:
                        continue

                world = worlds.get(resolved_scope_id)
                if world is None:
                    world = await self.bot.db.get_world(resolved_scope_id)
                    worlds[resolved_scope_id] = world

                await self._run_automation_for(scope, resolved_user_id, world, now)

                pending = await self._notification_snapshot(
                    resolved_scope_id,
                    resolved_user_id,
                    world,
                    now,
                )
                if pending is None:
                    continue
                plant_indexes, batch_indexes = pending
                notifications = []
                if plant_indexes:
                    notifications.append(f"🌿 **{len(plant_indexes)} Plants** are ready!")
                if batch_indexes:
                    notifications.append(f"⚗️ **{len(batch_indexes)} Batches** are done!")
                world_name = (
                    "Open World"
                    if resolved_scope_id == OPEN_WORLD_SCOPE_ID
                    else guild.name
                )
                try:
                    target = await self.bot.fetch_user(resolved_user_id)
                    await target.send(
                        embed=discord.Embed(
                            title=f"📟 Pager Alert — {world_name}",
                            description="\n".join(notifications),
                            color=discord.Color.green(),
                        )
                    )
                except discord.Forbidden:
                    # The player's DMs are closed, so this page can never
                    # land. Fall through to the flag commit below anyway:
                    # marking the work as notified takes the player out of
                    # the candidate query instead of re-fetching and
                    # re-DMing them every two minutes forever. Other
                    # Discord errors keep the old behaviour — the outer
                    # handler skips the commit and the page is retried.
                    logger.info(
                        "Pager DM blocked (DMs closed) scope %s user %s; "
                        "marking the pending work as notified",
                        resolved_scope_id,
                        resolved_user_id,
                    )
                await self._commit_notification_flags(
                    resolved_scope_id,
                    resolved_user_id,
                    world,
                    now,
                    plant_indexes,
                    batch_indexes,
                )
            except discord.DiscordException:
                continue
            except Exception as exc:
                logger.exception(
                    "Notification check failed for scope %s, user %s: %s",
                    resolved_scope_id,
                    resolved_user_id,
                    exc,
                )
                continue

    async def _run_automation_for(self, scope, user_id: int, world: dict, now: float) -> None:
        """Let an owner's Grow Crew process finished work before paging.

        Runs under the scope lock ahead of the notification snapshot, so
        a player whose crew handled everything simply gets no pager DM.
        """
        try:
            async with self.bot.db.scope_lock(scope.scope_id):
                profile = await self.bot.db.get_profile(scope.scope_id, user_id)
                if not automation_active(profile):
                    return
                result = run_automation(
                    profile,
                    world,
                    scope,
                    user_id=user_id,
                    now=now,
                )
                if any(result.values()):
                    self.bot.db.mark_profile_dirty(scope.scope_id, user_id)
        except Exception:
            logger.exception(
                "Automation failed for scope %s, user %s",
                scope.scope_id,
                user_id,
            )

    async def _notification_snapshot(
        self,
        scope_id: int,
        user_id: int,
        world: dict,
        now: float,
    ) -> tuple[list[int], list[int]] | None:
        async with self.bot.db.scope_lock(scope_id):
            profile = await self.bot.db.get_profile(scope_id, user_id)
            settings = profile.get("settings", {})
            if not isinstance(settings, dict):
                settings = {}
            preferences = normalize_notification_preferences(
                settings.get("notifications", True),
                settings.get(NOTIFICATION_CATEGORIES_KEY),
            )
            if not preferences.enabled:
                return None

            plant_indexes = []
            if preferences.plant_ready:
                for index, plant in enumerate(profile.get("plants", [])):
                    if not isinstance(plant, dict) or plant.get("notified"):
                        continue
                    if plant_is_ready(profile, world, plant, now=now):
                        plant_indexes.append(index)

            batch_indexes = []
            if preferences.lab_ready:
                for index, item in enumerate(profile.get("processing_queue", [])):
                    if item.get("notified"):
                        continue
                    if now >= float(item.get("finish_time", now + 1)):
                        batch_indexes.append(index)

            if not plant_indexes and not batch_indexes:
                return None
            return plant_indexes, batch_indexes

    async def _commit_notification_flags(
        self,
        scope_id: int,
        user_id: int,
        world: dict,
        now: float,
        plant_indexes: list[int],
        batch_indexes: list[int],
    ) -> None:
        changed = False
        async with self.bot.db.scope_lock(scope_id):
            profile = await self.bot.db.get_profile(scope_id, user_id)
            plants = profile.get("plants", [])
            queue = profile.get("processing_queue", [])

            for index in plant_indexes:
                if index >= len(plants):
                    continue
                plant = plants[index]
                if (
                    isinstance(plant, dict)
                    and not plant.get("notified")
                    and plant_is_ready(profile, world, plant, now=now)
                ):
                    plant["notified"] = True
                    changed = True

            for index in batch_indexes:
                if index >= len(queue):
                    continue
                item = queue[index]
                if (
                    not item.get("notified")
                    and now >= float(item.get("finish_time", now + 1))
                ):
                    item["notified"] = True
                    changed = True

            if changed:
                self.bot.db.mark_profile_dirty(scope_id, user_id)

    @notification_check.before_loop
    async def before_notification_check(self):
        await self.bot.wait_until_ready()

    @notification_check.error
    async def notification_check_error(self, error: Exception) -> None:
        logger.error("notification_check loop terminated: %s", error)
        await self._note_loop_result("notification_check", False)

    @tasks.loop(minutes=5)
    async def status_cycle(self):
        """Rotate status without exposing one server's private world state."""
        try:
            await self._supervise_loops()
        except Exception:
            logger.exception("Loop supervision check failed")
        try:
            await self._status_cycle_once()
        except Exception:
            logger.exception("Scheduled status cycle failed; the next iteration will still run")
            await self._note_loop_result("status_cycle", False)
        else:
            await self._note_loop_result("status_cycle", True)

    async def _supervise_loops(self) -> None:
        """Report any scheduled loop that is no longer running.

        Loop bodies record their own results, and a terminated loop's
        error handler records its death — this catches the remaining
        silent cases (a start failure, an accidental cancel) within one
        status cycle. Reporting only: nothing restarts a loop here.
        """
        loops = {
            "game_cycle": self.game_cycle,
            "notification_check": self.notification_check,
            "status_cycle": self.status_cycle,
            "data_snapshot": self.data_snapshot,
        }
        for name, loop in loops.items():
            if not loop.is_running():
                logger.error("Scheduled loop %s is not running", name)
                await self._note_loop_result(name, False)

    @tasks.loop(hours=168)
    async def data_snapshot(self):
        """Weekly whole-database snapshot export (see data_export).

        write_snapshot skips when the newest snapshot is under six days
        old, so this loop firing at boot after a restart or deploy is
        harmless — the cadence stays weekly, not per-restart.
        """
        try:
            from data_export import write_snapshot

            path = await write_snapshot(self.bot.db)
            if path is not None:
                logger.info("📦 Data snapshot written: %s", path.name)
        except Exception:
            logger.exception("Scheduled data snapshot failed; the next iteration will still run")
            await self._note_loop_result("data_snapshot", False)
        else:
            await self._note_loop_result("data_snapshot", True)

    async def _status_cycle_once(self):
        server_count = len(self.bot.guilds)
        statuses = [
            f"Growing in {server_count:,} servers 🌿",
            "Solo Grow + Open World 🌍",
            "/idle • Build your empire",
        ]
        await self.bot.change_presence(activity=discord.Game(name=random.choice(statuses)))

    @status_cycle.before_loop
    async def before_status_cycle(self):
        await self.bot.wait_until_ready()

    @status_cycle.error
    async def status_cycle_error(self, error: Exception) -> None:
        logger.error("status_cycle loop terminated: %s", error)
        await self._note_loop_result("status_cycle", False)

    @data_snapshot.before_loop
    async def before_data_snapshot(self):
        await self.bot.wait_until_ready()

    @data_snapshot.error
    async def data_snapshot_error(self, error: Exception) -> None:
        logger.error("data_snapshot loop terminated: %s", error)
        await self._note_loop_result("data_snapshot", False)


async def setup(bot):
    await bot.add_cog(Tasks(bot))
