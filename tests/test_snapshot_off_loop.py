"""Audit finding D10: snapshot serialisation runs off the event loop.

write_snapshot used to json.dumps + gzip.compress + write the whole
database inline in an async function called from the weekly loop,
stalling heartbeats and every interaction for the duration. The blob
work now runs in asyncio.to_thread; the output format is unchanged.
"""

import asyncio
import gzip
import json
import threading
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import data_export  # noqa: E402


class _FakeDb:
    def __init__(self):
        self.rows = {
            "global_accounts": [{"user_id": 7, "data": {"grams": 5}}],
            "guild_profiles": [{"guild_id": 1, "user_id": 7, "data": {"level": 3}}],
            "guild_worlds": [],
        }

    async def export_snapshot(self):
        return self.rows


def test_snapshot_blob_written_off_loop_and_byte_valid(tmp_path, monkeypatch):
    seen_threads = []
    real = data_export._write_snapshot_blob

    def spy(payload, directory):
        seen_threads.append(threading.current_thread())
        return real(payload, directory)

    monkeypatch.setattr(data_export, "_write_snapshot_blob", spy)
    main_thread = threading.current_thread()

    path = asyncio.run(data_export.write_snapshot(_FakeDb(), tmp_path, force=True))

    assert path is not None and path.exists()
    assert seen_threads and seen_threads[0] is not main_thread
    payload = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
    assert payload["format"] == "idle-grow-op-snapshot-v1"
    assert payload["counts"] == {
        "global_accounts": 1,
        "guild_profiles": 1,
        "guild_worlds": 0,
    }
    assert payload["records"]["guild_profiles"][0]["data"]["level"] == 3


def test_snapshot_freshness_skip_still_applies(tmp_path):
    db = _FakeDb()
    first = asyncio.run(data_export.write_snapshot(db, tmp_path, force=True))
    assert first is not None
    second = asyncio.run(data_export.write_snapshot(db, tmp_path))
    assert second is None
