"""Audit finding D17: sync only when the command tree actually changed.

sync_global_commands used to publish on every boot (up to 3 attempts
on failure), so a crash-looping bot burned Discord's daily
registration budget re-publishing an identical tree. The pruned tree
is now hashed; the hash of the last successful publication is kept in
a small state record, and an unchanged tree skips the sync call
entirely. A changed tree gets exactly one sync attempt sequence.
"""

import asyncio
from pathlib import Path
from types import SimpleNamespace
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main  # noqa: E402


class _FakeTree:
    def __init__(self, commands):
        self._commands = list(commands)
        self.sync_calls = 0

    def get_commands(self):
        return list(self._commands)

    def remove_command(self, name):
        self._commands = [c for c in self._commands if c.name != name]

    async def sync(self):
        self.sync_calls += 1
        return list(self._commands)


def _commands(*extra):
    names = set(main.REQUIRED_PUBLIC_COMMANDS) | set(extra)
    return [SimpleNamespace(name=name) for name in sorted(names)]


def test_unchanged_tree_skips_sync(tmp_path, monkeypatch):
    monkeypatch.setattr(
        main, "COMMAND_SYNC_STATE_PATH", tmp_path / "command-sync-state.json"
    )
    tree = _FakeTree(_commands("shop", "plant"))

    synced = asyncio.run(main.sync_global_commands(tree))
    assert tree.sync_calls == 1
    assert [c.name for c in synced] == ["idle"]

    # Second boot, identical tree: no sync call at all.
    tree2 = _FakeTree(_commands("shop", "plant"))
    synced2 = asyncio.run(main.sync_global_commands(tree2))
    assert tree2.sync_calls == 0
    assert [c.name for c in synced2] == ["idle"]


def test_changed_tree_syncs_exactly_once(tmp_path, monkeypatch):
    monkeypatch.setattr(
        main, "COMMAND_SYNC_STATE_PATH", tmp_path / "command-sync-state.json"
    )
    tree = _FakeTree(_commands("shop"))
    asyncio.run(main.sync_global_commands(tree))
    assert tree.sync_calls == 1

    class RichCommand(SimpleNamespace):
        def to_dict(self):
            return {"name": self.name, "description": "changed payload"}

    # Same names, different publishable payload -> different hash.
    changed = _FakeTree([RichCommand(name="idle")])
    asyncio.run(main.sync_global_commands(changed))
    assert changed.sync_calls == 1

    # And the new hash is now the recorded one.
    again = _FakeTree([RichCommand(name="idle")])
    asyncio.run(main.sync_global_commands(again))
    assert again.sync_calls == 0


def test_failed_sync_does_not_record_hash(tmp_path, monkeypatch):
    monkeypatch.setattr(
        main, "COMMAND_SYNC_STATE_PATH", tmp_path / "command-sync-state.json"
    )

    class FailingTree(_FakeTree):
        async def sync(self):
            self.sync_calls += 1
            raise main.discord.HTTPException(
                SimpleNamespace(status=500, reason="err"), "boom"
            )

    async def no_sleep(_delay):
        return None

    monkeypatch.setattr(main.asyncio, "sleep", no_sleep)
    tree = FailingTree(_commands())
    try:
        asyncio.run(main.sync_global_commands(tree))
    except RuntimeError:
        pass
    else:
        raise AssertionError("failing sync should raise")
    assert tree.sync_calls == main.COMMAND_SYNC_ATTEMPTS
    assert main._stored_command_tree_hash() is None
