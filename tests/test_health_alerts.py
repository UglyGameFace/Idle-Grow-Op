"""Loop health monitor contract: alert on a sustained failure streak,
stay quiet during it, and reset on recovery."""

from __future__ import annotations

import asyncio

from health_alerts import LoopHealthMonitor


def test_alerts_only_after_the_threshold():
    monitor = LoopHealthMonitor(failure_threshold=3, alert_cooldown_seconds=3600)
    assert monitor.record("game_cycle", False, now=1000.0) is False
    assert monitor.record("game_cycle", False, now=1001.0) is False
    assert monitor.record("game_cycle", False, now=1002.0) is True
    assert monitor.consecutive_failures("game_cycle") == 3


def test_alert_throttles_for_the_cooldown_then_can_fire_again():
    monitor = LoopHealthMonitor(failure_threshold=2, alert_cooldown_seconds=3600)
    assert monitor.record("x", False, now=0.0) is False
    assert monitor.record("x", False, now=1.0) is True
    assert monitor.record("x", False, now=100.0) is False  # still cooling down
    assert monitor.record("x", False, now=3700.0) is True  # cooldown over


def test_success_resets_the_streak():
    monitor = LoopHealthMonitor(failure_threshold=3, alert_cooldown_seconds=3600)
    monitor.record("x", False, now=0.0)
    monitor.record("x", False, now=1.0)
    assert monitor.record("x", True, now=2.0) is False
    assert monitor.consecutive_failures("x") == 0
    assert monitor.record("x", False, now=3.0) is False  # streak restarts


def test_loops_are_tracked_independently():
    monitor = LoopHealthMonitor(failure_threshold=2, alert_cooldown_seconds=60)
    monitor.record("a", False, now=0.0)
    assert monitor.record("b", False, now=0.0) is False
    assert monitor.record("a", False, now=1.0) is True
    assert monitor.consecutive_failures("b") == 1


class _Owner:
    def __init__(self):
        self.sent = []

    async def send(self, message):
        self.sent.append(message)


class _Info:
    def __init__(self, owner):
        self.owner = owner


class _Bot:
    def __init__(self, owner):
        self._owner = owner

    async def application_info(self):
        return _Info(self._owner)


def test_tasks_dm_the_owner_on_a_sustained_failure_and_survive_dm_errors():
    from tasks import Tasks

    async def run():
        owner = _Owner()
        cog = Tasks(_Bot(owner))
        for _ in range(2):
            await cog._note_loop_result("game_cycle", False)
        assert owner.sent == []
        await cog._note_loop_result("game_cycle", False)
        assert len(owner.sent) == 1
        assert "game_cycle" in owner.sent[0]
        await cog._note_loop_result("game_cycle", True)  # recovery: no message

        class _ClosedDM:
            async def send(self, message):
                raise RuntimeError("DMs closed")

        cog2 = Tasks(_Bot(_ClosedDM()))
        for _ in range(3):
            await cog2._note_loop_result("game_cycle", False)  # must not raise

    asyncio.run(run())
