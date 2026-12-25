import asyncio
import json

import httpx2
import pytest
from doubles import ScriptedPrompts, cara_host
from harnessed import ToolError
from harnessed.models import ToolMessage
from harnessed.testing import ScriptedModel, call, mount_plugin, reply

from cara import run_channels
from cara.extensions.hue import BeatSyncSettings, BeatSyncTools, HueBeatSync


def _tools():
    settings = BeatSyncSettings()
    beat_sync = HueBeatSync(settings)
    return BeatSyncTools(beat_sync)


def test_agent_sends_only_requested_overrides_and_never_replaces_a_busy_stream(
    monkeypatch,
):
    requests = []

    async def respond(transport, request):
        requests.append((request.method, request.url.path, json.loads(request.content)))
        if len(requests) == 1:
            return httpx2.Response(200, json={"running": True, "area": "Studio"})
        return httpx2.Response(409, json={"detail": "already streaming to 'Studio'"})

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    model = ScriptedModel(
        [
            call(BeatSyncTools.start_hue_music_sync),
            call(
                BeatSyncTools.start_hue_music_sync,
                area="Den",
                mode="sweep",
                brightness=25,
                intensity=0,
            ),
            reply("Still in the studio."),
        ]
    )
    prompts = ScriptedPrompts("Start the lights.")
    beat_sync = _tools()
    host = cara_host(model, plugins=[beat_sync], host_plugins=[prompts])
    asyncio.run(run_channels(host))

    assert requests == [
        ("POST", "/start", {}),
        (
            "POST",
            "/start",
            {
                "area": "Den",
                "visual": {"mode": "sweep", "brightness": 25, "intensity": 0},
            },
        ),
    ]
    started, busy = [
        m for m in model.requests[-1].messages if isinstance(m, ToolMessage)
    ]
    assert json.loads(started.text) == {"running": True, "area": "Studio"}
    assert busy.is_error
    assert "already streaming to 'Studio'" in busy.text


def test_stop_checks_the_current_area_across_sessions(monkeypatch):
    requests = []

    async def respond(transport, request):
        requests.append((request.method, request.url.path))
        if request.url.path == "/stop":
            return httpx2.Response(200, json={"running": False, "area": None})
        return httpx2.Response(200, json={"running": True, "area": "Studio"})

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)

    async def exercise():
        beat_sync = _tools()
        async with mount_plugin(beat_sync) as first:
            await first.start_hue_music_sync()
        async with mount_plugin(beat_sync) as second:
            with pytest.raises(ToolError, match="Studio"):
                await second.stop_hue_music_sync(area="Den")
            stopped = await second.stop_hue_music_sync(area="studio")
            assert not stopped.running

    asyncio.run(exercise())
    assert requests == [
        ("POST", "/start"),
        ("GET", "/status"),
        ("GET", "/status"),
        ("POST", "/stop"),
    ]


def test_unavailable_server_does_not_block_the_next_request(monkeypatch):
    async def respond(transport, request):
        if request.url.path == "/start":
            raise httpx2.ReadTimeout("timed out")
        return httpx2.Response(200, json={"running": False, "area": None})

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)

    async def exercise():
        beat_sync = _tools()
        async with asyncio.timeout(3), mount_plugin(beat_sync) as plugin:
            with pytest.raises(ToolError, match="hue_music_sync_status"):
                await plugin.start_hue_music_sync()
            status = await plugin.stop_hue_music_sync(area="Studio")
            assert not status.running

    asyncio.run(exercise())
