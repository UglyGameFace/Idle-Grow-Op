"""Audit finding D14: farming/automation registrations declare cooldowns.

The panel path never runs the discord.py invocation pipeline, so the
registry's CooldownSpec is the only rate limit a panel action has.
plant/harvest/status/strains/automation previously declared none.
The GUARD must reject a second plant/harvest inside the declared
window and admit it again after the window expires.
"""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import game_hub
import panel_actions
from game_hub import GameHubView
from panel_actions import GUARD, PANEL_ACTIONS, ActionOnCooldown, CooldownGuard


def test_farming_and_automation_registrations_declare_cooldowns():
    for name in ("plant", "harvest", "status", "strains", "automation"):
        spec = PANEL_ACTIONS[name].cooldown
        assert spec is not None, name
        assert spec.rate == 1
        assert 0 < spec.per <= 30  # short, per-user, neighbouring scale


def test_guard_rejects_second_call_inside_window_and_admits_after():
    now = [1_000.0]
    guard = CooldownGuard(clock=lambda: now[0])
    for name in ("plant", "harvest"):
        spec = PANEL_ACTIONS[name].cooldown
        guard.acquire(name, spec, user_id=42, guild_id=123, channel_id=456)
        try:
            guard.acquire(name, spec, user_id=42, guild_id=123, channel_id=456)
        except ActionOnCooldown as exc:
            assert 0 < exc.retry_after <= spec.per
        else:
            raise AssertionError(f"second {name} inside the window was admitted")
        now[0] += spec.per + 0.1
        guard.acquire(name, spec, user_id=42, guild_id=123, channel_id=456)


class _Response:
    def __init__(self):
        self.done = False

    def is_done(self):
        return self.done

    async def defer(self, **kwargs):
        self.done = True

    async def send_message(self, message, *, ephemeral=False):
        self.done = True


def test_dispatcher_enforces_the_declared_plant_cooldown(monkeypatch):
    async def scenario():
        calls = []

        async def handler(cog, ctx, **kwargs):
            calls.append(kwargs)

        real = PANEL_ACTIONS["plant"]
        fake = replace(real, handler=handler, cog_name="FakeCog")
        monkeypatch.setattr(
            game_hub, "PANEL_ACTIONS", {**game_hub.PANEL_ACTIONS, "plant": fake}
        )
        bot = SimpleNamespace(get_cog=lambda name: SimpleNamespace())
        view = GameHubView(SimpleNamespace(bot=bot), 777, 123)
        view.refresh_original = AsyncMock()

        def interaction():
            return SimpleNamespace(
                user=SimpleNamespace(id=777, guild_permissions=None),
                guild=SimpleNamespace(id=123),
                guild_id=123,
                channel=SimpleNamespace(id=456),
                response=_Response(),
                followup=SimpleNamespace(send=AsyncMock()),
            )

        try:
            await view.run_command(interaction(), "plant", count=1, strain_name="schwag")
            assert len(calls) == 1

            second = interaction()
            await view.run_command(second, "plant", count=1, strain_name="schwag")
            assert len(calls) == 1  # rejected by the GUARD, handler not run
            second.followup.send.assert_awaited_once()
            assert "Try again in" in second.followup.send.await_args.args[0]
        finally:
            GUARD.reset(
                "plant",
                real.cooldown,
                user_id=777,
                guild_id=123,
                channel_id=456,
            )

    asyncio.run(scenario())
