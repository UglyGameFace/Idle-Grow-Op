import asyncio
import inspect
from types import SimpleNamespace

import pytest

# Commands whose callbacks have been converted to enter through
# GameResponder.from_context. This list grows cog by cog; when it covers
# every hub-routed command it must be replaced by SAFE_HUB_COMMANDS itself
# so the contract can never drift from the hub's allow-list.
CONVERTED_COMMANDS = [
    "auction",
    "auction list",
    "bid",
    "collect",
    "harvest",
    "heat",
    "heist",
    "heiststats",
    "inventory",
    "lab",
    "launder",
    "leaderboard",
    "plant",
    "process",
    "sell",
    "status",
    "steal",
    "topheists",
]


@pytest.fixture(scope="module")
def loaded_bot():
    from scoped_database import ScopedDatabaseManager

    class SmokeBackend:
        async def load(self, key):
            return None

        async def save_many(self, records):
            return None

        async def list_guild_leaderboard(self, guild_id, *, limit=10):
            return []

        async def list_guild_heist_leaderboard(self, guild_id, *, limit=10):
            return []

        async def list_guild_casino_leaderboard(
            self, guild_id, *, metric="casino_total_profit", limit=10
        ):
            return []

        async def list_notification_candidates(self, guild_ids):
            return []

    async def build():
        import main

        database = ScopedDatabaseManager(SmokeBackend(), flush_interval=3600)
        await database.start()
        main.bot.db = database
        await main.load_extensions()
        return main.bot, database

    bot, database = asyncio.run(build())
    yield bot
    asyncio.run(database.close())


@pytest.mark.parametrize("command_name", CONVERTED_COMMANDS)
def test_routed_callback_enters_through_responder(loaded_bot, command_name):
    command = loaded_bot.get_command(command_name)
    assert command is not None, command_name
    source = inspect.getsource(command.callback)
    assert "GameResponder.from_context(ctx)" in source, command_name


def test_no_production_module_references_the_deleted_adapter():
    import pathlib

    root = pathlib.Path(__file__).resolve().parent.parent
    for path in root.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "hub_context" not in text, path.name
        assert "HubInteractionContext" not in text, path.name
    assert not (root / "hub_context.py").exists()
