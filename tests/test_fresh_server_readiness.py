import asyncio
from contextlib import asynccontextmanager

from scoped_database import make_default_world
from world_modes import (
    WorldModeDenied,
    multiplayer_denial_message,
    require_multiplayer,
    resolve_game_scope,
)


class FreshDatabase:
    """A brand-new guild: the world is the production default, unconfigured."""

    def __init__(self):
        # The production creation path for a guild that has never played.
        self.world = make_default_world()
        self.profiles = {}
        self.lock = asyncio.Lock()

    def scope_lock(self, scope_id):
        return self.lock

    def account_lock(self, user_id):
        return self.lock

    @asynccontextmanager
    async def locked_scopes(self, *scope_ids):
        async with self.lock:
            yield

    async def get_world(self, scope_id):
        return self.world

    async def get_profile(self, scope_id, user_id):
        return self.profiles.setdefault((int(scope_id), int(user_id)), {})


def test_fresh_guild_defaults_to_solo_and_the_game_still_resolves():
    async def scenario():
        database = FreshDatabase()
        scope = await resolve_game_scope(database, 555, 42)
        assert scope.solo
        assert not scope.multiplayer
        return scope

    scope = asyncio.run(scenario())
    # Multiplayer features refuse — with directions, not a dead end.
    try:
        require_multiplayer(scope, "crew")
    except WorldModeDenied as exc:
        message = str(exc)
    else:  # pragma: no cover
        raise AssertionError("solo scope must deny multiplayer features")
    assert "Solo Grow" in message
    assert "/setup" in message


def test_denial_message_always_names_the_setup_path():
    async def scenario():
        database = FreshDatabase()
        return await resolve_game_scope(database, 555, 42)

    scope = asyncio.run(scenario())
    assert "/setup" in multiplayer_denial_message(scope, "auction")
