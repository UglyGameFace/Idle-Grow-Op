"""Dead interactions (audit D1): a NotFound 10062/10008 reaching the player
UI error path is logged once at WARNING and dropped — no feedback attempt,
no guild error report. Every other error keeps the full behaviour."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from player_ui_errors import report_player_ui_error


def _interaction():
    response = MagicMock()
    response.is_done = MagicMock(return_value=False)
    response.send_message = AsyncMock()
    followup = MagicMock()
    followup.send = AsyncMock()
    return SimpleNamespace(
        guild_id=123,
        user=SimpleNamespace(id=42),
        response=response,
        followup=followup,
    )


def _bot():
    return SimpleNamespace(report_command_error=AsyncMock())


def _not_found(code: int) -> discord.NotFound:
    response = SimpleNamespace(status=404, reason="Not Found")
    return discord.NotFound(response, {"message": "gone", "code": code})


def _run(error):
    bot = _bot()
    interaction = _interaction()
    item = SimpleNamespace(label="Crime")

    async def scenario():
        await report_player_ui_error(
            bot, interaction, error, item, surface="Game Hub"
        )

    asyncio.run(scenario())
    return bot, interaction


def test_dead_interaction_10062_is_quietly_dropped():
    bot, interaction = _run(_not_found(10062))
    interaction.response.send_message.assert_not_awaited()
    interaction.followup.send.assert_not_awaited()
    bot.report_command_error.assert_not_awaited()


def test_dead_interaction_10008_is_quietly_dropped():
    bot, interaction = _run(_not_found(10008))
    interaction.response.send_message.assert_not_awaited()
    interaction.followup.send.assert_not_awaited()
    bot.report_command_error.assert_not_awaited()


def test_other_not_found_codes_keep_full_behaviour():
    bot, interaction = _run(_not_found(10003))
    interaction.response.send_message.assert_awaited_once()
    bot.report_command_error.assert_awaited_once()


def test_generic_error_still_sends_feedback_and_reports():
    bot, interaction = _run(RuntimeError("boom"))
    interaction.response.send_message.assert_awaited_once()
    bot.report_command_error.assert_awaited_once()
