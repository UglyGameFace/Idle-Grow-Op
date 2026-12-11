"""Regression: the D17 tree hash must work with real discord.py commands.

PR #121 hashed the tree via Command.to_dict() with no arguments, but
discord.py 2.7.1's to_dict requires the tree — the first live boot
failed its sync with TypeError (the bot stayed online on the
previously published tree, and the new failure reporter fired as
designed). These tests use a real CommandTree and real app commands
so the payload path is exercised for real.
"""

import asyncio
from pathlib import Path
import sys

import discord
from discord.ext import commands

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main  # noqa: E402


def _bot_with_idle(description="Open the game panel"):
    bot = commands.Bot(
        command_prefix="!",
        intents=discord.Intents.none(),
        help_command=None,
    )

    @bot.tree.command(name="idle", description=description)
    async def idle_cmd(interaction):
        pass

    return bot


def test_hash_uses_real_to_dict_payloads():
    bot = _bot_with_idle()
    commands_list = list(bot.tree.get_commands())
    first = main._command_tree_hash(commands_list, bot.tree)
    second = main._command_tree_hash(list(bot.tree.get_commands()), bot.tree)
    assert first == second

    other = _bot_with_idle("A different description")
    changed = main._command_tree_hash(list(other.tree.get_commands()), other.tree)
    assert changed != first


def test_sync_with_real_tree_syncs_once_then_skips(tmp_path, monkeypatch):
    monkeypatch.setattr(
        main, "COMMAND_SYNC_STATE_PATH", tmp_path / "command-sync-state.json"
    )

    async def scenario():
        bot = _bot_with_idle()
        calls = 0

        async def fake_sync():
            nonlocal calls
            calls += 1
            return list(bot.tree.get_commands())

        bot.tree.sync = fake_sync
        synced = await main.sync_global_commands(bot.tree)
        assert calls == 1
        assert [c.name for c in synced] == ["idle"]

        # Unchanged real tree: the hash matches, no second publication.
        synced = await main.sync_global_commands(bot.tree)
        assert calls == 1
        assert [c.name for c in synced] == ["idle"]
        await bot.close()

    asyncio.run(scenario())
