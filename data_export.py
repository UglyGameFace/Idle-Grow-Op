"""Whole-database snapshot exports.

Player progress lives only in the Neon database. Neon keeps its own
backups, but until now there was no copy outside it that the bot owner
controls. A snapshot is one gzipped JSON file holding every account,
profile, and world record exactly as persisted — enough to rebuild the
game's state after a database loss.

Snapshots land in ./backups next to the code, which is inside the app
directory Discloud's own backup feature covers, and rotate: only the
newest KEEP_SNAPSHOTS are retained. The weekly loop skips writing when
the newest snapshot is younger than MIN_SNAPSHOT_AGE, so bot restarts
(which fire loops immediately) can't churn the rotation.
"""
import asyncio
import gzip
import json
import time
from datetime import datetime, timezone
from pathlib import Path

SNAPSHOT_DIR = Path(__file__).resolve().parent / "backups"
SNAPSHOT_PREFIX = "growop-snapshot-"
KEEP_SNAPSHOTS = 4
MIN_SNAPSHOT_AGE_SECONDS = 6 * 24 * 3600  # just under the weekly cadence


def _snapshot_files(directory: Path) -> list[Path]:
    if not directory.exists():
        return []
    return sorted(directory.glob(f"{SNAPSHOT_PREFIX}*.json.gz"))


def newest_snapshot_age_seconds(directory: Path, *, now: float | None = None) -> float | None:
    files = _snapshot_files(directory)
    if not files:
        return None
    return (now if now is not None else time.time()) - files[-1].stat().st_mtime


async def write_snapshot(db, directory: Path = SNAPSHOT_DIR, *, force: bool = False) -> Path | None:
    """Write a snapshot unless a fresh one already exists.

    Returns the written path, or None when skipped for freshness (and
    force is False). Raises on backend/export failure so callers can
    report it — a failed backup must never look like a successful one.
    """
    if not force:
        age = newest_snapshot_age_seconds(directory)
        if age is not None and age < MIN_SNAPSHOT_AGE_SECONDS:
            return None
    records = await db.export_snapshot()
    payload = {
        "format": "idle-grow-op-snapshot-v1",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "counts": {table: len(rows) for table, rows in records.items()},
        "records": records,
    }
    # Serialising and compressing the whole database grows with the
    # player count; doing it inline stalled the event loop (and every
    # interaction's response window) for the duration (finding D10).
    return await asyncio.to_thread(_write_snapshot_blob, payload, directory)


def _write_snapshot_blob(payload: dict, directory: Path) -> Path:
    """Serialise, compress and write one snapshot file (blocking I/O)."""
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    path = directory / f"{SNAPSHOT_PREFIX}{stamp}.json.gz"
    blob = gzip.compress(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        compresslevel=6,
    )
    path.write_bytes(blob)
    for stale in _snapshot_files(directory)[:-KEEP_SNAPSHOTS]:
        stale.unlink()
    return path
