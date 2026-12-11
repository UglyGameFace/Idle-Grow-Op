import asyncio
import signal
from copy import deepcopy

from persistence_scope import RecordKey
from scoped_database import ScopedDatabaseManager

import main as bot_main


class MemoryBackend:
    def __init__(self):
        self.records = {}

    async def load(self, key: RecordKey):
        value = self.records.get(key.cache_key)
        return deepcopy(value) if value is not None else None

    async def save_many(self, records, balance_events=()):
        for key, value in records.items():
            self.records[key.cache_key] = deepcopy(dict(value))


class FakeLoop:
    def __init__(self):
        self.handlers = {}
        self.tasks = []

    def add_signal_handler(self, sig, callback, *args):
        self.handlers[sig] = (callback, args)

    def create_task(self, coro):
        self.tasks.append(coro)
        return coro


class FakeBot:
    def __init__(self):
        self.close_calls = 0

    async def close(self):
        self.close_calls += 1


def test_shutdown_handlers_registered_for_sigterm_and_sigint():
    bot = FakeBot()
    loop = FakeLoop()

    registered = bot_main.install_shutdown_signal_handlers(bot, loop=loop)

    assert registered == ("SIGTERM", "SIGINT")
    assert signal.SIGTERM in loop.handlers
    assert signal.SIGINT in loop.handlers


def test_sigterm_callback_closes_the_bot():
    async def scenario():
        bot = FakeBot()
        loop = FakeLoop()
        bot_main.install_shutdown_signal_handlers(bot, loop=loop)

        callback, args = loop.handlers[signal.SIGTERM]
        callback(*args)
        assert len(loop.tasks) == 1
        await loop.tasks[0]
        assert bot.close_calls == 1

    asyncio.run(scenario())


def test_database_close_flushes_pending_writes():
    async def scenario():
        backend = MemoryBackend()
        database = ScopedDatabaseManager(backend)

        profile = await database.get_profile(100, 200)
        profile["grams"] = 12345
        database.mark_profile_dirty(100, 200)
        assert backend.records == {}

        await database.close()

        saved = [value for value in backend.records.values()]
        assert len(saved) == 1
        assert saved[0]["grams"] == 12345

    asyncio.run(scenario())
