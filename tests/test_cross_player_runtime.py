from contextlib import asynccontextmanager
import asyncio
import time
from types import SimpleNamespace

import pytest

import crime as crime_module
from crime import Crime
from economy import Economy
from world_mode_contracts import POLICY_SERVER, new_world_mode_config


class MemoryDatabase:
    def __init__(self, *, fail_user_id=None):
        self.lock = asyncio.Lock()
        config = new_world_mode_config()
        config.update({"policy": POLICY_SERVER, "configured": True})
        self.worlds = {123: {"world_mode_config": config}}
        self.profiles = {
            (123, 42): {
                "grams": 1_000,
                "dirty_cash": 0,
                "heat": 0,
                "jail_until": 0,
                "items": {},
                "stats": {},
                "achievements": [],
                "level": 1,
                "xp": 0,
            },
            (123, 77): {
                "grams": 500,
                "dirty_cash": 0,
                "heat": 0,
                "jail_until": 0,
                "items": {},
                "stats": {},
                "achievements": [],
                "level": 1,
                "xp": 0,
            },
        }
        self.fail_user_id = fail_user_id
        self.dirty_profiles = set()

    def scope_lock(self, scope_id):
        return self.lock

    def account_lock(self, user_id):
        return self.lock

    @asynccontextmanager
    async def locked_scopes(self, *scope_ids):
        async with self.lock:
            yield

    async def get_world(self, scope_id):
        return self.worlds[int(scope_id)]

    async def get_profile(self, scope_id, user_id):
        user_id = int(user_id)
        if user_id == self.fail_user_id:
            raise RuntimeError("simulated profile load failure")
        return self.profiles[(int(scope_id), user_id)]

    def mark_profile_dirty(self, scope_id, user_id):
        self.dirty_profiles.add((int(scope_id), int(user_id)))


class CommandStub:
    def __init__(self):
        self.reset_count = 0

    def reset_cooldown(self, _ctx):
        self.reset_count += 1


class ContextStub:
    def reset_cooldown(self):
        self.cooldown_resets = getattr(self, "cooldown_resets", 0) + 1

    def __init__(self):
        self.author = SimpleNamespace(id=42, name="Actor", mention="<@42>")
        self.guild = SimpleNamespace(id=123)
        self.command = CommandStub()
        self.sent = []

    async def send(self, *args, **kwargs):
        self.sent.append((args, kwargs))


def target():
    return SimpleNamespace(id=77, name="Target", mention="<@77>")








def test_successful_steal_conserves_victim_wallet_into_dirty_cash(monkeypatch):
    async def scenario():
        db = MemoryDatabase()
        ctx = ContextStub()
        cog = Crime(SimpleNamespace(db=db))

        monkeypatch.setattr(crime_module.random, "random", lambda: 0.0)
        monkeypatch.setattr(crime_module.random, "uniform", lambda _a, _b: 0.20)
        monkeypatch.setattr(crime_module, "add_progress", lambda *args, **kwargs: None)
        monkeypatch.setattr(crime_module, "check_achievements", lambda *args, **kwargs: [])

        before_value = (
            db.profiles[(123, 77)]["grams"]
            + db.profiles[(123, 42)]["dirty_cash"]
        )

        await Crime.steal(cog, ctx, target())

        robber = db.profiles[(123, 42)]
        victim = db.profiles[(123, 77)]
        assert victim["grams"] == 400
        assert robber["dirty_cash"] == 100
        assert victim["grams"] + robber["dirty_cash"] == before_value
        assert robber["stats"]["steals"] == 1
        assert db.dirty_profiles == {(123, 42), (123, 77)}
        assert "SUCCESS" in ctx.sent[-1][0][0]

    asyncio.run(scenario())


def test_too_poor_robbery_target_causes_zero_partial_mutation(monkeypatch):
    async def scenario():
        db = MemoryDatabase()
        db.profiles[(123, 77)]["grams"] = 50
        ctx = ContextStub()
        cog = Crime(SimpleNamespace(db=db))

        monkeypatch.setattr(crime_module.random, "random", lambda: 0.0)
        monkeypatch.setattr(crime_module.random, "uniform", lambda _a, _b: 0.20)
        monkeypatch.setattr(crime_module, "add_progress", lambda *args, **kwargs: None)
        monkeypatch.setattr(crime_module, "check_achievements", lambda *args, **kwargs: [])

        robber_before = dict(db.profiles[(123, 42)])
        victim_before = dict(db.profiles[(123, 77)])

        await Crime.steal(cog, ctx, target())

        assert db.profiles[(123, 42)] == robber_before
        assert db.profiles[(123, 77)] == victim_before
        assert db.dirty_profiles == set()
        assert ctx.cooldown_resets == 1
        assert "too poor to rob" in ctx.sent[-1][0][0]

    asyncio.run(scenario())


def _stub_crime_roll(monkeypatch):
    monkeypatch.setattr(crime_module.random, "random", lambda: 0.0)
    monkeypatch.setattr(crime_module.random, "uniform", lambda _a, _b: 0.20)
    monkeypatch.setattr(crime_module, "add_progress", lambda *args, **kwargs: None)
    monkeypatch.setattr(crime_module, "check_achievements", lambda *args, **kwargs: [])


def test_steal_blocked_by_persisted_cooldown_with_fresh_guard_state(monkeypatch):
    async def scenario():
        db = MemoryDatabase()
        # Simulate a restart: no panel-guard state exists anywhere, only
        # the persisted timestamp in the profile blob.
        db.profiles[(123, 42)]["last_steal_at"] = time.time()
        ctx = ContextStub()
        cog = Crime(SimpleNamespace(db=db))
        _stub_crime_roll(monkeypatch)

        await Crime.steal(cog, ctx, target())

        assert "Steal cooldown" in ctx.sent[-1][0][0]
        assert db.profiles[(123, 77)]["grams"] == 500
        assert db.profiles[(123, 42)]["dirty_cash"] == 0
        assert db.profiles[(123, 42)]["stats"].get("steals", 0) == 0
        assert db.dirty_profiles == set()

    asyncio.run(scenario())


def test_steal_allowed_once_persisted_cooldown_expires(monkeypatch):
    async def scenario():
        db = MemoryDatabase()
        db.profiles[(123, 42)]["last_steal_at"] = time.time() - (
            crime_module.STEAL_COOLDOWN + 1
        )
        ctx = ContextStub()
        cog = Crime(SimpleNamespace(db=db))
        _stub_crime_roll(monkeypatch)

        before = time.time()
        await Crime.steal(cog, ctx, target())

        robber = db.profiles[(123, 42)]
        assert "SUCCESS" in ctx.sent[-1][0][0]
        assert robber["stats"]["steals"] == 1
        assert robber["last_steal_at"] >= before

    asyncio.run(scenario())


def test_too_poor_target_records_no_persisted_steal_cooldown(monkeypatch):
    async def scenario():
        db = MemoryDatabase()
        db.profiles[(123, 77)]["grams"] = 50
        ctx = ContextStub()
        cog = Crime(SimpleNamespace(db=db))
        _stub_crime_roll(monkeypatch)

        await Crime.steal(cog, ctx, target())

        assert "too poor to rob" in ctx.sent[-1][0][0]
        assert ctx.cooldown_resets == 1
        assert "last_steal_at" not in db.profiles[(123, 42)]

    asyncio.run(scenario())


def test_launder_persists_cooldown_and_blocks_after_restart(monkeypatch):
    async def scenario():
        db = MemoryDatabase()
        db.profiles[(123, 42)]["dirty_cash"] = 2_000
        _stub_crime_roll(monkeypatch)

        ctx = ContextStub()
        cog = Crime(SimpleNamespace(db=db))
        await Crime.launder(cog, ctx, "all")

        robber = db.profiles[(123, 42)]
        assert robber["dirty_cash"] == 0
        assert robber["last_launder_at"] >= 1

        # Fresh cog (restart): the persisted timestamp must still block.
        robber["dirty_cash"] = 1_000
        ctx2 = ContextStub()
        cog2 = Crime(SimpleNamespace(db=db))
        await Crime.launder(cog2, ctx2, "all")
        assert "Launder cooldown" in ctx2.sent[-1][0][0]
        assert robber["dirty_cash"] == 1_000

        # After the window passes, laundering works again.
        robber["last_launder_at"] = time.time() - (
            crime_module.LAUNDER_COOLDOWN + 1
        )
        ctx3 = ContextStub()
        await Crime.launder(cog2, ctx3, "all")
        assert robber["dirty_cash"] == 0

    asyncio.run(scenario())
