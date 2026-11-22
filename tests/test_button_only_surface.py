"""Button-only surface: /game is the only public slash command.

Every other command stays registered in the framework — the panel
dispatches the same callbacks internally — but is pruned from the
application-command tree before sync, and typed prefix commands only
answer the bot owner (the admin maintenance tools). These tests pin
that contract plus the panel homes of the last features that used to
be slash-only (concentrate selling, the Grow Crew toggle, the strain
database, server setup, sesh starters, and Ask the Plug).
"""
import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

sys.path.insert(0, str(__file__).rsplit("/tests/", 1)[0])

from game_hub import GameHubView  # noqa: E402
from hub_components import HubChatModal  # noqa: E402
from main import PUBLIC_COMMANDS, IdleGrowBot, prune_to_public_commands  # noqa: E402
from world_modes import GameScope, MODE_SERVER, POLICY_SERVER  # noqa: E402


def scope():
    return GameScope(
        guild_id=123,
        user_id=42,
        policy=POLICY_SERVER,
        mode=MODE_SERVER,
        scope_id=123,
        selection_explicit=True,
    )


def _button(view, label):
    for item in view.children:
        if getattr(item, "label", None) == label:
            return item
    raise AssertionError(f"button {label!r} not found")


def test_public_commands_are_idle_only():
    assert PUBLIC_COMMANDS == frozenset({"idle"})


def test_prune_leaves_only_idle_in_the_tree():
    class FakeTree:
        def __init__(self, names):
            self._commands = [SimpleNamespace(name=n) for n in names]

        def get_commands(self):
            return list(self._commands)

        def remove_command(self, name):
            self._commands = [c for c in self._commands if c.name != name]

    tree = FakeTree(["idle", "sell", "setup", "crew", "sesh", "chat"])
    removed = prune_to_public_commands(tree)
    assert [c.name for c in tree.get_commands()] == ["idle"]
    assert sorted(removed) == ["chat", "crew", "sell", "sesh", "setup"]


def test_prefix_commands_answer_only_the_owner():
    async def scenario():
        bot = IdleGrowBot(
            command_prefix="!", intents=discord.Intents.none(), help_command=None
        )
        bot.process_commands = AsyncMock()
        player = SimpleNamespace(bot=False, id=1001)
        owner = SimpleNamespace(bot=False, id=2002)
        other_bot = SimpleNamespace(bot=True, id=3003)

        async def is_owner(user):
            return user.id == 2002

        bot.is_owner = is_owner
        await bot.on_message(SimpleNamespace(author=player, content="!sell all"))
        bot.process_commands.assert_not_awaited()
        await bot.on_message(SimpleNamespace(author=owner, content="!snapshot"))
        bot.process_commands.assert_awaited_once()
        await bot.on_message(SimpleNamespace(author=other_bot, content="!sell all"))
        assert bot.process_commands.await_count == 1

    asyncio.run(scenario())


def _hub(page, profile=None):
    view = GameHubView(SimpleNamespace(), 42, 123, page=page)
    view.rebuild(scope(), profile or {"grams": 0, "plants": [], "items": {}}, {})
    return view


def test_last_features_have_panel_buttons():
    assert _button(_hub("lab"), "Sell Concentrates") is not None
    assert _button(_hub("progress"), "Grow Crew") is not None
    assert _button(_hub("grow"), "Strain Database") is not None
    assert _button(_hub("settings"), "Server Setup") is not None
    social = _hub("social")
    assert _button(social, "Start Sesh") is not None
    assert _button(social, "Movie Night") is not None
    assert _button(social, "Karaoke") is not None
    assert _button(social, "Ask the Plug") is not None


def test_automation_button_toggles_from_current_state():
    async def scenario(profile):
        view = GameHubView(SimpleNamespace(), 42, 123, page="progress")
        view.state = AsyncMock(return_value=(scope(), profile, {}))
        view.run_command = AsyncMock()
        interaction = SimpleNamespace(
            response=SimpleNamespace(is_done=lambda: True)
        )
        await view.handle_action(interaction, "automation")
        return view.run_command.await_args

    args = asyncio.run(scenario({"settings": {}}))
    assert args.args[1] == "automation" and args.kwargs == {"mode": "off"}
    args = asyncio.run(scenario({"settings": {"automation_enabled": False}}))
    assert args.kwargs == {"mode": "on"}


def test_sellconc_button_sells_all_concentrates():
    async def scenario():
        view = GameHubView(SimpleNamespace(), 42, 123, page="lab")
        view.run_command = AsyncMock()
        interaction = SimpleNamespace(
            response=SimpleNamespace(is_done=lambda: True)
        )
        await view.handle_action(interaction, "sellconc_all")
        return view.run_command.await_args

    args = asyncio.run(scenario())
    assert args.args[1] == "sellconc" and args.kwargs == {"amount": "all"}


def test_chat_modal_routes_the_question():
    async def scenario():
        view = GameHubView(SimpleNamespace(), 42, 123, page="social")
        view.run_command = AsyncMock()
        modal = HubChatModal(view)
        modal.message_input._value = "which strain should I plant?"
        interaction = SimpleNamespace(
            response=SimpleNamespace(send_message=AsyncMock())
        )
        await modal.on_submit(interaction)
        return view.run_command.await_args

    args = asyncio.run(scenario())
    assert args.args[1] == "chat"
    assert args.kwargs == {"message": "which strain should I plant?"}
