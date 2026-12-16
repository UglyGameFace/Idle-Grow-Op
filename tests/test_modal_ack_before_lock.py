"""Modal submits must be acknowledged before any lock wait.

Regression for the live Play Cups failure (2026-12-15): the player
submitted the casino bet modal (bet 100, cup 1) and Discord showed
"Something went wrong. Try again." with the modal left open, while the
bot logged nothing at all.

The dispatch path for money actions used to claim the interaction,
check the panel action lock, and then wait to acquire that lock BEFORE
the body's first acknowledgement (the defer lives in the body, inside
the lock hold). Any wait on that lock — a competing action acquiring
it between the check and the hold, or a slow previous action — parked
the submit unacknowledged, and Discord kills an unacknowledged modal
submit after ~3 seconds with exactly that generic error. No exception
is raised on the bot side while it waits, so nothing is logged.

The fix acknowledges (defers) a locked-command submit BEFORE the lock
check/wait, matching the defer-first ordering the rest of the panel
already uses (slash launch, shop, notifications, refresh). The
duplicate-action rejection and the replay rejection both answer
through the followup when the response is already done, so their
player-visible behavior is unchanged.
"""

import asyncio
import datetime
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext import commands

from gambling import Gambling
from game_hub import GameHub, GameHubView
from hub_components import HubCasinoBetModal
from utils import normalize_profile_inventory
from world_modes import POLICY_SERVER, new_world_mode_config


class _MemoryDatabase:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.profile = {
            "grams": 5_000,
            "level": 5,
            "xp": 0,
            "plants": [],
            "items": {},
            "flower_stash": {},
            "concentrates": {},
            "stats": {},
            "achievements": [],
        }
        self.world = {
            "world_mode_config": {
                **new_world_mode_config(),
                "policy": POLICY_SERVER,
                "configured": True,
            },
            "weather": "Sunny",
        }
        self.dirty = []

    def scope_lock(self, scope_id):
        return self.lock

    def account_lock(self, user_id):
        return self.lock

    @asynccontextmanager
    async def locked_scopes(self, *scope_ids):
        async with self.lock:
            yield

    async def get_profile(self, scope_id, user_id):
        normalize_profile_inventory(self.profile)
        return self.profile

    async def get_world(self, scope_id):
        return self.world

    def mark_profile_dirty(self, scope_id, user_id):
        self.dirty.append((scope_id, user_id))


class _Response:
    """Records the order of acknowledgement calls."""

    def __init__(self, events):
        self.done = False
        self.events = events

    def is_done(self):
        return self.done

    async def defer(self, **kwargs):
        self.events.append("defer")
        self.done = True

    async def send_message(self, content=None, **kwargs):
        self.events.append("send_message")
        self.done = True


async def _setup():
    bot = commands.Bot(
        command_prefix="!",
        intents=discord.Intents.none(),
        help_command=None,
    )
    database = _MemoryDatabase()
    bot.db = database
    await bot.add_cog(Gambling(bot))
    hub = GameHub(bot)
    await bot.add_cog(hub)
    view = GameHubView(hub, 42, 123, page="casino")
    view.selected_casino_game = "cups"
    panel_message = SimpleNamespace(edit=AsyncMock(return_value=None))
    view.message = panel_message
    return bot, database, view, panel_message


def _cups_interaction(events, panel_message):
    sent = []

    async def followup_send(content=None, **kwargs):
        sent.append(content)
        return SimpleNamespace()

    interaction = SimpleNamespace(
        id=424242,
        user=SimpleNamespace(id=42, name="Tester"),
        guild=SimpleNamespace(id=123),
        guild_id=123,
        channel=SimpleNamespace(id=456),
        created_at=datetime.datetime.now(datetime.timezone.utc),
        message=None,
        response=_Response(events),
        followup=SimpleNamespace(send=followup_send),
        original_response=AsyncMock(return_value=panel_message),
    )
    interaction._followup_sent = sent
    return interaction


def _cups_modal(view):
    modal = HubCasinoBetModal(view, "cups")
    modal.bet._value = "100"
    modal.choice._value = "1"
    return modal


def test_cups_modal_submit_defers_before_waiting_for_action_lock():
    async def scenario():
        bot, database, view, panel_message = await _setup()
        try:
            events = []
            hold_entered = asyncio.Event()
            release_hold = asyncio.Event()
            real_hold = view._hold_action_lock

            @asynccontextmanager
            async def slow_hold():
                # Simulate the lock wait: entering the hold is delayed,
                # as when a competing action holds the panel lock.
                events.append("hold_wait_start")
                hold_entered.set()
                await release_hold.wait()
                async with real_hold():
                    yield

            view._hold_action_lock = slow_hold
            interaction = _cups_interaction(events, panel_message)
            submit = asyncio.create_task(
                _cups_modal(view).on_submit(interaction)
            )
            await asyncio.wait_for(hold_entered.wait(), timeout=2)

            # While the submit is still waiting for the lock, Discord
            # must already have its acknowledgement.
            assert events[0] == "defer", events
            assert interaction.response.done is True

            release_hold.set()
            await asyncio.wait_for(submit, timeout=5)

            # And the game itself then ran to completion.
            assert len(interaction._followup_sent) == 1
            assert "Prize was under" in interaction._followup_sent[0]
            assert database.profile["grams"] != 5_000
        finally:
            await bot.close()

    asyncio.run(scenario())


def test_cups_modal_submit_while_lock_held_rejects_visibly_without_playing():
    async def scenario():
        bot, database, view, panel_message = await _setup()
        try:
            events = []
            hold_ready = asyncio.Event()
            release_hold = asyncio.Event()

            async def holder():
                async with view._hold_action_lock():
                    hold_ready.set()
                    await release_hold.wait()

            holder_task = asyncio.create_task(holder())
            await asyncio.wait_for(hold_ready.wait(), timeout=2)
            interaction = _cups_interaction(events, panel_message)
            await _cups_modal(view).on_submit(interaction)
            release_hold.set()
            await holder_task

            # The rejection is a real player-visible answer (through the
            # followup, since the submit was acknowledged first), and
            # no bet was placed.
            assert interaction._followup_sent == [
                "⏳ Your previous game action is still finishing. "
                "No duplicate action was started."
            ]
            assert database.profile["grams"] == 5_000
            assert database.dirty == []
        finally:
            await bot.close()

    asyncio.run(scenario())
