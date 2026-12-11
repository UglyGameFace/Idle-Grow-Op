"""Audit finding D13 (bug half): welcome-back negative away clamp.

A corrupt/future last_login produced a negative `away`, and the
negative value also failed the re-stamp condition, so the bad
timestamp persisted forever. Now away clamps at 0 and a future stamp
is re-stamped to now. World catch-up behaviour is untouched.
"""

import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

from game_hub import GameHub
from scoped_database import make_default_profile
from world_modes import GameScope, MODE_SERVER, POLICY_SERVER


class _MemoryDatabase:
    def __init__(self, profile):
        self.profile = profile
        self.dirty = []
        self.lock = asyncio.Lock()

    def scope_lock(self, scope_id):
        return self.lock

    @asynccontextmanager
    async def locked_scopes(self, *scope_ids):
        async with self.lock:
            yield

    async def get_profile(self, scope_id, user_id):
        return self.profile

    def mark_profile_dirty(self, scope_id, user_id):
        self.dirty.append((scope_id, user_id))


def _scope():
    return GameScope(
        guild_id=123,
        user_id=42,
        policy=POLICY_SERVER,
        mode=MODE_SERVER,
        scope_id=123,
        selection_explicit=True,
    )


def test_future_last_login_clamps_away_and_restamps():
    async def scenario():
        profile = make_default_profile()
        profile["last_login"] = time.time() + 86_400  # a day in the future
        database = _MemoryDatabase(profile)
        cog = GameHub(SimpleNamespace(db=database))

        before = time.time()
        summary = await cog._welcome_back(_scope(), profile, {}, 42)
        after = time.time()

        assert summary is None  # away clamped to 0: no welcome-back moment
        assert before <= profile["last_login"] <= after  # re-stamped to now
        assert database.dirty == [(123, 42)]

        # And the corrected stamp behaves like a normal fresh login.
        database.dirty.clear()
        assert await cog._welcome_back(_scope(), profile, {}, 42) is None

    asyncio.run(scenario())
