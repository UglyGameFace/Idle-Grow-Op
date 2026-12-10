"""Ordering proofs for the defer-first hot paths (audit finding B5).

Each test drives one of the five paths with a recording interaction and
asserts the interaction response (defer) is initiated before any
database/API await in that path.
"""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import world_modes as world_modes_module
from game_hub import GameHubView
from progression import Progression
from sesh import Sesh, SeshSession
from world_mode_contracts import POLICY_SERVER, new_world_mode_config
from world_modes import ConfirmWorldPolicyView


class RecordingResponse:
    def __init__(self, events):
        self.events = events
        self._done = False

    def is_done(self):
        return self._done

    async def defer(self, **kwargs):
        self.events.append("defer")
        self._done = True

    async def send_message(self, *args, **kwargs):
        self.events.append("send_message")

    async def edit_message(self, *args, **kwargs):
        self.events.append("edit_message")


class RecordingFollowup:
    def __init__(self, events):
        self.events = events

    async def send(self, *args, **kwargs):
        self.events.append("followup_send")


class RecordingInteraction:
    def __init__(self, *, user=None, guild=None):
        self.events = []
        self.response = RecordingResponse(self.events)
        self.followup = RecordingFollowup(self.events)
        self.user = user
        self.guild = guild
        self.guild_id = guild.id if guild is not None else None

    async def edit_original_response(self, **kwargs):
        self.events.append("edit_original_response")


def run(coro):
    return asyncio.run(coro)


def test_hub_automation_defers_before_loading_state():
    async def scenario():
        view = GameHubView(SimpleNamespace(), 42, 123, page="progress")
        interaction = RecordingInteraction()

        async def fake_state():
            interaction.events.append("state")
            return SimpleNamespace(), {"settings": {}}, SimpleNamespace()

        async def fake_run_command(*args, **kwargs):
            interaction.events.append("run_command")

        view.state = fake_state
        view.run_command = fake_run_command

        await view.handle_action(interaction, "automation")

        assert interaction.events == ["defer", "state", "run_command"]

    run(scenario())


def test_prestige_confirm_defers_before_profile_read():
    async def scenario():
        events = []

        class Db:
            def scope_lock(self, scope_id):
                return asyncio.Lock()

            async def get_profile(self, scope_id, user_id):
                events.append("get_profile")
                return {"level": 1, "xp": 0, "items": {}, "stats": {}}

            def mark_profile_dirty(self, scope_id, user_id):
                events.append("mark_dirty")

        cog = Progression(SimpleNamespace(db=Db()))
        interaction = RecordingInteraction()
        original_defer = interaction.response.defer

        async def recording_defer(**kwargs):
            events.append("defer")
            await original_defer(**kwargs)

        interaction.response.defer = recording_defer
        interaction.edit_original_response = AsyncMock(
            side_effect=lambda **kw: events.append("edit_original_response")
        )
        view = SimpleNamespace(
            scope_id=123, owner_id=42, children=[], stop=lambda: None
        )

        await cog._apply_prestige(interaction, view)

        assert events[0] == "defer"
        assert events.index("defer") < events.index("get_profile")
        assert events[-1] == "edit_original_response"

    run(scenario())


def test_world_policy_confirm_defers_before_policy_write(monkeypatch):
    async def scenario():
        events = []

        async def fake_set_policy(db, guild_id, policy):
            events.append("set_policy")

        async def fake_embed(db, guild):
            events.append("build_embed")
            return SimpleNamespace()

        monkeypatch.setattr(world_modes_module, "set_server_policy", fake_set_policy)
        monkeypatch.setattr(
            world_modes_module, "build_server_mode_embed", fake_embed
        )

        cog = SimpleNamespace(
            bot=SimpleNamespace(db=SimpleNamespace(), get_cog=lambda name: None)
        )
        view = ConfirmWorldPolicyView(cog, 42, 123, "server")
        interaction = RecordingInteraction(
            user=SimpleNamespace(id=42), guild=SimpleNamespace(id=123)
        )
        interaction.events = events
        interaction.response = RecordingResponse(events)
        interaction.followup = RecordingFollowup(events)
        interaction.edit_original_response = AsyncMock(
            side_effect=lambda **kw: events.append("edit_original_response")
        )

        await view.confirm.callback(interaction)

        assert events[0] == "defer"
        assert events.index("defer") < events.index("set_policy")
        assert events[-1] == "edit_original_response"

    run(scenario())


def test_sesh_private_room_defers_before_any_work():
    async def scenario():
        cog = Sesh(SimpleNamespace(db=SimpleNamespace()))
        interaction = RecordingInteraction(
            user=SimpleNamespace(id=42), guild=SimpleNamespace(id=123)
        )

        await cog.create_private_room(interaction, (123, 999))

        # No session exists, so the path ends at the first followup —
        # but the defer must still have come first.
        assert interaction.events == ["defer", "followup_send"]

    run(scenario())


def test_sesh_puff_pass_defers_before_scope_and_profile_loads():
    async def scenario():
        config = new_world_mode_config()
        config.update({"policy": POLICY_SERVER, "configured": True})

        class Db:
            def __init__(self, events):
                self.events = events
                self.worlds = {123: {"world_mode_config": config}}
                self.profiles = {(123, 42): {"xp": 0, "level": 1, "items": {}}}

            def scope_lock(self, scope_id):
                return asyncio.Lock()

            async def get_world(self, scope_id):
                return self.worlds[int(scope_id)]

            async def get_profile(self, scope_id, user_id):
                self.events.append("get_profile")
                return self.profiles[(int(scope_id), int(user_id))]

            def mark_profile_dirty(self, scope_id, user_id):
                self.events.append("mark_dirty")

        channel = SimpleNamespace(id=999, members=[])
        member = SimpleNamespace(
            id=42,
            bot=False,
            display_name="Actor",
            voice=SimpleNamespace(channel=channel),
        )
        other = SimpleNamespace(
            id=77,
            bot=False,
            display_name="Partner",
            voice=SimpleNamespace(channel=channel),
        )
        channel.members = [member, other]

        interaction = RecordingInteraction(
            user=member, guild=SimpleNamespace(id=123)
        )
        events = interaction.events
        cog = Sesh(SimpleNamespace(db=Db(events)))
        session = SeshSession(
            guild_id=123,
            voice_channel_id=999,
            text_channel_id=555,
            message_id=1,
            host_id=42,
            session_type="sesh",
            note=None,
            media_url=None,
            started_at=time.time(),
        )
        cog._sesh_sessions[(123, 999)] = session

        await cog.handle_puff_pass(interaction, (123, 999))

        assert events[0] == "defer"
        assert events.index("defer") < events.index("get_profile")
        assert events[-1] == "followup_send"

    run(scenario())
