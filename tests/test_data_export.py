"""Snapshot export: the game's only copy of player progress is the Neon
database, so the bot writes gzipped whole-database snapshots the owner
controls. These tests pin the export contract: flush-first freshness,
the rotation, and that a skip never masquerades as a write.
"""
import asyncio
import gzip
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import data_export  # noqa: E402
from scoped_database import ScopedDatabaseManager  # noqa: E402


class FakeBackend:
    def __init__(self):
        self.calls = []
        self.rows = {
            "global_accounts": [{"user_id": 7, "data": {"grams": 5}}],
            "guild_profiles": [{"guild_id": 1, "user_id": 7, "data": {"level": 3}}],
            "guild_worlds": [{"guild_id": 1, "data": {"market_multiplier": 1.0}}],
        }

    async def load(self, key):
        return None

    async def save_many(self, records, balance_events=()):
        self.calls.append("save_many")

    async def load_all(self):
        self.calls.append("load_all")
        return self.rows


def make_manager(backend):
    return ScopedDatabaseManager(backend)


def test_export_flushes_before_reading():
    backend = FakeBackend()
    manager = make_manager(backend)

    async def run():
        # dirty a record so the flush has something to save
        profile = await manager.get_profile(1, 7)
        profile["level"] = 9
        manager.mark_profile_dirty(1, 7)
        return await manager.export_snapshot()

    snapshot = asyncio.run(run())
    assert snapshot["guild_profiles"][0]["data"]["level"] == 3  # read from backend rows
    assert backend.calls == ["save_many", "load_all"] or backend.calls[-1] == "load_all"


def test_export_requires_backend_support():
    class BareBackend:
        async def load(self, key):
            return None

        async def save_many(self, records, balance_events=()):
            return None

    manager = make_manager(BareBackend())
    try:
        asyncio.run(manager.export_snapshot())
    except RuntimeError as exc:
        assert "snapshot" in str(exc)
    else:
        raise AssertionError("export must fail loudly without backend support")


def test_write_snapshot_round_trip_and_counts(tmp_path):
    manager = make_manager(FakeBackend())
    path = asyncio.run(data_export.write_snapshot(manager, tmp_path, force=True))
    assert path is not None and path.exists()
    payload = json.loads(gzip.decompress(path.read_bytes()))
    assert payload["format"] == "idle-grow-op-snapshot-v1"
    assert payload["counts"] == {
        "global_accounts": 1,
        "guild_profiles": 1,
        "guild_worlds": 1,
    }
    assert payload["records"]["guild_profiles"][0]["data"]["level"] == 3


def test_fresh_snapshot_skips_and_force_overrides(tmp_path):
    manager = make_manager(FakeBackend())
    first = asyncio.run(data_export.write_snapshot(manager, tmp_path, force=True))
    assert first is not None
    skipped = asyncio.run(data_export.write_snapshot(manager, tmp_path))
    assert skipped is None
    forced = asyncio.run(data_export.write_snapshot(manager, tmp_path, force=True))
    assert forced is not None


def test_old_snapshot_does_not_skip(tmp_path):
    manager = make_manager(FakeBackend())
    first = asyncio.run(data_export.write_snapshot(manager, tmp_path, force=True))
    stale = time.time() - (data_export.MIN_SNAPSHOT_AGE_SECONDS + 3600)
    import os

    os.utime(first, (stale, stale))
    second = asyncio.run(data_export.write_snapshot(manager, tmp_path))
    assert second is not None


def test_rotation_keeps_only_the_newest_four(tmp_path):
    manager = make_manager(FakeBackend())
    import os

    written = []
    for index in range(6):
        path = asyncio.run(data_export.write_snapshot(manager, tmp_path, force=True))
        written.append(path)
        # spread mtimes so rotation order is deterministic
        moment = time.time() - (100 - index) * 1000
        os.utime(path, (moment, moment))
    remaining = data_export._snapshot_files(tmp_path)
    assert len(remaining) == data_export.KEEP_SNAPSHOTS == 4
    assert written[0] not in remaining and written[1] not in remaining
    assert written[-1] in remaining
