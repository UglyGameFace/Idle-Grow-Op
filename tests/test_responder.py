import asyncio
import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from discord.ext import commands

from responder import GameResponder


def _interaction(*, acknowledged=False):
    response = SimpleNamespace(
        is_done=lambda: acknowledged,
        sent=[],
    )

    async def send_message(content=None, **kwargs):
        response.sent.append((content, kwargs))

    response.send_message = send_message
    followup = SimpleNamespace(sent=[])

    async def followup_send(content=None, **kwargs):
        followup.sent.append((content, kwargs))
        return SimpleNamespace(kind="followup")

    followup.send = followup_send
    return SimpleNamespace(
        user=SimpleNamespace(id=42),
        guild=SimpleNamespace(id=123),
        channel=SimpleNamespace(id=456),
        message=None,
        created_at=datetime.datetime.now(datetime.timezone.utc),
        response=response,
        followup=followup,
        original_response=AsyncMock(return_value=SimpleNamespace(kind="original")),
    )


def test_responder_is_not_a_context_and_has_no_fabricated_message():
    responder = GameResponder(SimpleNamespace(), _interaction(), SimpleNamespace())
    assert not isinstance(responder, commands.Context)
    assert not hasattr(responder, "message")
    assert not hasattr(responder, "prefix")
    assert not hasattr(responder, "invoke")


def test_responder_send_first_response_is_ephemeral_and_returns_original():
    async def scenario():
        interaction = _interaction()
        responder = GameResponder(SimpleNamespace(), interaction, SimpleNamespace())
        sent = await responder.send("hello", view=None)
        assert sent.kind == "original"
        _, kwargs = interaction.response.sent[0]
        assert kwargs["ephemeral"] is True
        assert "view" not in kwargs

    asyncio.run(scenario())


def test_responder_send_after_ack_uses_followup():
    async def scenario():
        interaction = _interaction(acknowledged=True)
        responder = GameResponder(SimpleNamespace(), interaction, SimpleNamespace())
        sent = await responder.send("again")
        assert sent.kind == "followup"
        _, kwargs = interaction.followup.sent[0]
        assert kwargs["ephemeral"] is True
        assert kwargs["wait"] is True

    asyncio.run(scenario())


def test_responder_from_context_delegates_send_and_cooldown():
    async def scenario():
        real_send = AsyncMock(return_value="message")
        reset = SimpleNamespace(calls=[])
        command = SimpleNamespace(
            reset_cooldown=lambda ctx: reset.calls.append(ctx)
        )
        ctx = SimpleNamespace(
            bot=SimpleNamespace(),
            interaction=None,
            author=SimpleNamespace(id=42),
            guild=SimpleNamespace(id=123),
            channel=SimpleNamespace(id=456),
            command=command,
            send=real_send,
        )
        responder = GameResponder.from_context(ctx)
        assert await responder.send("hi") == "message"
        real_send.assert_awaited_once()
        responder.reset_cooldown()
        assert reset.calls == [ctx]

    asyncio.run(scenario())


def test_responder_defer_reflects_the_wrapped_invocation():
    # Interaction-backed (hub path): the dispatcher already deferred, so
    # there is no defer to offer — callbacks probing for one must see None.
    responder = GameResponder(SimpleNamespace(), _interaction(), SimpleNamespace())
    assert responder.defer is None
    # Context-backed (slash path): the real Context's defer shows through.
    defer = AsyncMock()
    ctx = SimpleNamespace(
        bot=SimpleNamespace(),
        interaction=None,
        author=SimpleNamespace(id=42),
        guild=SimpleNamespace(id=123),
        channel=SimpleNamespace(id=456),
        command=None,
        defer=defer,
        send=AsyncMock(),
    )
    wrapped = GameResponder.from_context(ctx)
    assert wrapped.defer is defer


def test_responder_reset_cooldown_uses_command_buckets():
    class ProbeCog(commands.Cog):
        @commands.hybrid_command(name="probe-steal")
        @commands.cooldown(1, 300, commands.BucketType.user)
        async def probe_steal(self, ctx):
            pass

    steal = ProbeCog.probe_steal
    interaction = _interaction()
    responder = GameResponder(SimpleNamespace(), interaction, steal)
    # Preparing cooldowns against the responder must work exactly like it
    # did against the old adapter: buckets key off author/guild/channel,
    # timestamped by the interaction instead of a fabricated message.
    responder.prepare_cooldowns(steal)
    with pytest.raises(commands.CommandOnCooldown):
        responder.prepare_cooldowns(steal)
    responder.reset_cooldown()
    responder.prepare_cooldowns(steal)  # no raise after reset
