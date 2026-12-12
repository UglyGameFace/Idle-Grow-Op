import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext import commands

import main


def _server_error(status=503):
    response = SimpleNamespace(status=status, reason="Service Unavailable")
    return discord.DiscordServerError(response, "upstream connect error")


class PrefixContext:
    def __init__(self):
        self.sent = []
        self.guild = SimpleNamespace(id=111)
        self.channel = SimpleNamespace(id=999)
        self.author = SimpleNamespace(id=42)
        self.command = SimpleNamespace(qualified_name="idle")

    async def send(self, message):
        self.sent.append(message)


def test_prefix_discord_server_error_is_not_reported(monkeypatch, caplog):
    async def scenario():
        ctx = PrefixContext()
        reporter = AsyncMock()
        monkeypatch.setattr(main, "_report_error", reporter)

        error = commands.CommandInvokeError(_server_error())
        with caplog.at_level(logging.WARNING, logger=main.logger.name):
            await main.on_command_error(ctx, error)

        assert ctx.sent == [main.DISCORD_TROUBLE_MESSAGE]
        reporter.assert_not_awaited()
        warnings = [
            record
            for record in caplog.records
            if record.levelno == logging.WARNING and "Discord server error" in record.getMessage()
        ]
        assert len(warnings) == 1
        assert "idle" in warnings[0].getMessage()
        assert "111" in warnings[0].getMessage()
        assert "42" in warnings[0].getMessage()

    asyncio.run(scenario())


def test_prefix_genuine_error_is_still_reported(monkeypatch):
    async def scenario():
        ctx = PrefixContext()
        reporter = AsyncMock()
        monkeypatch.setattr(main, "_report_error", reporter)

        error = commands.CommandInvokeError(RuntimeError("boom"))
        await main.on_command_error(ctx, error)

        reporter.assert_awaited_once()
        args, kwargs = reporter.await_args
        assert args[0] == "Prefix command failure"
        assert "command=idle" in args[1]
        assert kwargs["guild_id"] == 111
        assert ctx.sent == [
            "❌ Something went wrong running that command. The error was recorded."
        ]

    asyncio.run(scenario())


def test_prefix_forbidden_is_still_reported(monkeypatch):
    async def scenario():
        ctx = PrefixContext()
        reporter = AsyncMock()
        monkeypatch.setattr(main, "_report_error", reporter)

        response = SimpleNamespace(status=403, reason="Forbidden")
        error = commands.CommandInvokeError(
            discord.Forbidden(response, "Missing Access")
        )
        await main.on_command_error(ctx, error)

        reporter.assert_awaited_once()
        args, _kwargs = reporter.await_args
        assert args[0] == "Prefix command failure"
        assert "error=Forbidden" in args[1]
        assert ctx.sent == [
            "❌ Something went wrong running that command. The error was recorded."
        ]

    asyncio.run(scenario())


class Response:
    def __init__(self, *, done=False):
        self.done = done
        self.messages = []

    def is_done(self):
        return self.done

    async def send_message(self, message, *, ephemeral=False):
        self.messages.append((message, ephemeral))
        self.done = True


class Followup:
    def __init__(self):
        self.messages = []

    async def send(self, message, *, ephemeral=False):
        self.messages.append((message, ephemeral))


def _slash_interaction(*, done=False):
    response = Response(done=done)
    followup = Followup()
    interaction = SimpleNamespace(
        command=SimpleNamespace(qualified_name="idle"),
        guild_id=111,
        channel_id=999,
        user=SimpleNamespace(id=42),
        response=response,
        followup=followup,
    )
    return interaction, response, followup


def test_slash_discord_server_error_is_not_reported(monkeypatch, caplog):
    async def scenario():
        interaction, response, followup = _slash_interaction()
        reporter = AsyncMock()
        monkeypatch.setattr(main, "_report_error", reporter)

        error = SimpleNamespace(original=_server_error())
        with caplog.at_level(logging.WARNING, logger=main.logger.name):
            await main._tree_error(interaction, error)

        assert response.messages == [(main.DISCORD_TROUBLE_MESSAGE, True)]
        assert followup.messages == []
        reporter.assert_not_awaited()
        warnings = [
            record
            for record in caplog.records
            if record.levelno == logging.WARNING and "Discord server error" in record.getMessage()
        ]
        assert len(warnings) == 1
        assert "idle" in warnings[0].getMessage()

    asyncio.run(scenario())


def test_slash_discord_server_error_uses_followup_after_ack(monkeypatch):
    async def scenario():
        interaction, response, followup = _slash_interaction(done=True)
        reporter = AsyncMock()
        monkeypatch.setattr(main, "_report_error", reporter)

        error = SimpleNamespace(original=_server_error())
        await main._tree_error(interaction, error)

        assert response.messages == []
        assert followup.messages == [(main.DISCORD_TROUBLE_MESSAGE, True)]
        reporter.assert_not_awaited()

    asyncio.run(scenario())


def test_slash_genuine_error_is_still_reported(monkeypatch):
    async def scenario():
        interaction, response, followup = _slash_interaction()
        reporter = AsyncMock()
        monkeypatch.setattr(main, "_report_error", reporter)

        error = SimpleNamespace(original=RuntimeError("boom"))
        await main._tree_error(interaction, error)

        reporter.assert_awaited_once()
        args, kwargs = reporter.await_args
        assert args[0] == "Slash command failure"
        assert "command=idle" in args[1]
        assert kwargs["guild_id"] == 111
        assert response.messages == [
            ("❌ Something went wrong running that command. The error was recorded.", True)
        ]
        assert followup.messages == []

    asyncio.run(scenario())
