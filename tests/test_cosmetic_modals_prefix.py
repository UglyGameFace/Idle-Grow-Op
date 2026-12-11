"""Audit cosmetics C4–C6: modal-layer validation and the prefix hub path.

C4 — the crash cashout float had no range check at the modal layer (the
handler clamps silently to [1.1, 50.0]); the modal now rejects out-of
range values with a visible error.
C5 — the auction list modal only caught int-parse errors; it now mirrors
validate_auction_prices (prices > 0, buyout rules) at the modal layer.
C6 — a prefix /idle invocation posted a public hub panel; it now replies
with a short note pointing at the slash command and posts no panel.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from game_hub import GameHub, GameHubView
from hub_components import HubAuctionListModal, HubCasinoBetModal


def _view():
    return GameHubView(SimpleNamespace(bot=SimpleNamespace()), 42, 123)


def _interaction():
    return SimpleNamespace(
        guild_id=123,
        user=SimpleNamespace(id=42),
        response=SimpleNamespace(send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def _set(input_field, value):
    # TextInput.value is read-only; submitted values land in _value.
    input_field._value = value


# --- C4 -----------------------------------------------------------------


def _crash_modal(choice):
    modal = HubCasinoBetModal(_view(), "crash")
    modal.hub_view.run_command = AsyncMock()
    _set(modal.bet, "100")
    _set(modal.choice, choice)
    return modal


def test_crash_cashout_below_range_rejected_at_modal():
    async def scenario():
        modal = _crash_modal("1.05")
        interaction = _interaction()
        await modal.on_submit(interaction)
        interaction.response.send_message.assert_awaited_once()
        message = interaction.response.send_message.await_args.args[0]
        assert "between 1.1 and 50.0" in message
        assert interaction.response.send_message.await_args.kwargs["ephemeral"] is True
        modal.hub_view.run_command.assert_not_awaited()

    asyncio.run(scenario())


def test_crash_cashout_above_range_rejected_at_modal():
    async def scenario():
        modal = _crash_modal("75")
        interaction = _interaction()
        await modal.on_submit(interaction)
        interaction.response.send_message.assert_awaited_once()
        assert "between 1.1 and 50.0" in (
            interaction.response.send_message.await_args.args[0]
        )
        modal.hub_view.run_command.assert_not_awaited()

    asyncio.run(scenario())


def test_crash_cashout_in_range_passes_through():
    async def scenario():
        for choice, expected in (("1.1", 1.1), ("2.0", 2.0), ("50.0", 50.0)):
            modal = _crash_modal(choice)
            interaction = _interaction()
            await modal.on_submit(interaction)
            interaction.response.send_message.assert_not_awaited()
            modal.hub_view.run_command.assert_awaited_once_with(
                interaction, "crash", bet="100", cashout=expected
            )

    asyncio.run(scenario())


# --- C5 -----------------------------------------------------------------


def _auction_modal(start, buyout):
    modal = HubAuctionListModal(_view())
    modal.hub_view.run_command = AsyncMock()
    _set(modal.item_name, "pager")
    _set(modal.start_price, start)
    _set(modal.buyout, buyout)
    return modal


def test_auction_nonpositive_start_rejected_at_modal():
    async def scenario():
        for start in ("0", "-250"):
            modal = _auction_modal(start, "0")
            interaction = _interaction()
            await modal.on_submit(interaction)
            interaction.response.send_message.assert_awaited_once()
            assert "Starting price must be positive" in (
                interaction.response.send_message.await_args.args[0]
            )
            modal.hub_view.run_command.assert_not_awaited()

    asyncio.run(scenario())


def test_auction_negative_buyout_rejected_at_modal():
    async def scenario():
        modal = _auction_modal("1000", "-5")
        interaction = _interaction()
        await modal.on_submit(interaction)
        interaction.response.send_message.assert_awaited_once()
        assert "cannot be negative" in (
            interaction.response.send_message.await_args.args[0]
        )
        modal.hub_view.run_command.assert_not_awaited()

    asyncio.run(scenario())


def test_auction_buyout_below_start_rejected_at_modal():
    async def scenario():
        modal = _auction_modal("1000", "500")
        interaction = _interaction()
        await modal.on_submit(interaction)
        interaction.response.send_message.assert_awaited_once()
        assert "cannot be lower than the starting price" in (
            interaction.response.send_message.await_args.args[0]
        )
        modal.hub_view.run_command.assert_not_awaited()

    asyncio.run(scenario())


def test_auction_valid_prices_pass_through():
    async def scenario():
        for buyout, expected_buyout in (("0", 0), ("2000", 2000)):
            modal = _auction_modal("1000", buyout)
            interaction = _interaction()
            await modal.on_submit(interaction)
            interaction.response.send_message.assert_not_awaited()
            modal.hub_view.run_command.assert_awaited_once_with(
                interaction,
                "auction list",
                item_name="pager",
                start_price=1000,
                buyout=expected_buyout,
            )

    asyncio.run(scenario())


# --- C6 -----------------------------------------------------------------


def test_prefix_idle_posts_no_panel_and_points_at_slash():
    async def scenario():
        cog = GameHub(SimpleNamespace(db=SimpleNamespace()))
        cog.state = AsyncMock(side_effect=AssertionError("prefix path must not load state"))
        ctx = SimpleNamespace(
            interaction=None,
            guild=SimpleNamespace(id=123),
            author=SimpleNamespace(id=42),
            send=AsyncMock(return_value=SimpleNamespace()),
        )
        await cog._send_hub_from_context(ctx)
        ctx.send.assert_awaited_once()
        args, kwargs = ctx.send.await_args
        assert "view" not in kwargs and "embed" not in kwargs
        note = args[0] if args else kwargs.get("content", "")
        assert "/idle" in note

    asyncio.run(scenario())
