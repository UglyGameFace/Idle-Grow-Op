import asyncio

import ai as ai_module
import sesh as sesh_module


def test_ai_cog_reuses_one_session_and_closes_it_on_unload():
    async def scenario():
        cog = ai_module.AI.__new__(ai_module.AI)
        cog._session = None

        first = await cog._get_session()
        second = await cog._get_session()
        assert first is second
        assert not first.closed

        await cog.cog_unload()
        assert first.closed
        assert cog._session is None

    asyncio.run(scenario())


def test_sesh_media_session_is_shared():
    async def scenario():
        sesh_module._media_session = None
        first = await sesh_module._get_media_session()
        second = await sesh_module._get_media_session()
        assert first is second
        await first.close()
        sesh_module._media_session = None

    asyncio.run(scenario())
