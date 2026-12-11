"""Loop supervision and the pager-DM closed-DM fix (audit D8/D9).

D8: a terminated loop's @loop.error handler reports the death to the
LoopHealthMonitor, and status_cycle's supervisor reports any loop that is
not running. D9: a pager DM that fails with Forbidden (DMs closed) still
commits the notified flags, so the player leaves the candidate query
instead of being re-fetched and re-DMed every two minutes."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from tasks import Tasks


def run(coro):
    return asyncio.run(coro)


def _bot():
    owner = SimpleNamespace(send=AsyncMock())
    bot = SimpleNamespace()
    bot.application_info = AsyncMock(
        return_value=SimpleNamespace(owner=owner)
    )
    bot._test_owner = owner
    return bot


def test_loop_error_handler_reports_to_health_monitor():
    bot = _bot()
    cog = Tasks(bot)

    async def scenario():
        for _ in range(3):
            await cog.game_cycle_error(RuntimeError("loop died"))

    run(scenario())

    assert cog._health.consecutive_failures("game_cycle") == 3
    # Third consecutive failure crosses the alert threshold: one owner DM.
    bot._test_owner.send.assert_awaited_once()


def test_supervisor_reports_loops_that_are_not_running():
    bot = _bot()
    cog = Tasks(bot)

    async def scenario():
        await cog._supervise_loops()

    run(scenario())

    for name in (
        "game_cycle",
        "notification_check",
        "status_cycle",
        "data_snapshot",
    ):
        assert cog._health.consecutive_failures(name) == 1


def _notification_cog(send_error):
    db = SimpleNamespace()
    db.list_notification_candidates = AsyncMock(return_value=[(123, 42)])
    db.get_world = AsyncMock(return_value={})
    bot = SimpleNamespace(db=db)
    target = SimpleNamespace(send=AsyncMock(side_effect=send_error))
    bot.fetch_user = AsyncMock(return_value=target)

    cog = Tasks(bot)
    cog._run_automation_for = AsyncMock()
    cog._notification_snapshot = AsyncMock(return_value=([0], []))
    cog._commit_notification_flags = AsyncMock()

    guild = SimpleNamespace(id=123, name="Guild")

    async def resolve_player_scope(_db, _user_id):
        return SimpleNamespace(scope_id=123)

    guild.resolve_player_scope = resolve_player_scope
    return cog, guild


def _forbidden() -> discord.Forbidden:
    response = SimpleNamespace(status=403, reason="Forbidden")
    return discord.Forbidden(
        response, {"message": "Cannot send messages to this user", "code": 50007}
    )


def test_forbidden_pager_dm_still_commits_notification_flags():
    cog, guild = _notification_cog(_forbidden())

    async def scenario():
        await cog._run_notification_check_for([guild])

    run(scenario())

    cog._commit_notification_flags.assert_awaited_once()
    args = cog._commit_notification_flags.await_args.args
    assert args[0] == 123
    assert args[1] == 42


def test_other_discord_errors_still_skip_the_commit():
    response = SimpleNamespace(status=500, reason="Internal Server Error")
    error = discord.HTTPException(
        response, {"message": "upstream exploded", "code": 0}
    )
    cog, guild = _notification_cog(error)

    async def scenario():
        await cog._run_notification_check_for([guild])

    run(scenario())

    cog._commit_notification_flags.assert_not_awaited()
