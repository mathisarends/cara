import asyncio
from collections.abc import Sequence
from datetime import datetime

import httpx2
from doubles import ScriptedPrompts, cara_host, in_background
from harnessed.models import ToolMessage
from harnessed.testing import ScriptedModel, call, reply

from cara.agent import run_channels
from cara.composition.integrations import build_integrations
from cara.integrations import Event, Worker
from integrations.huerise import create_integration as create_huerise
from integrations.huerise.settings import HueriseSettings
from integrations.spotify import create_integration as create_spotify
from integrations.spotify.settings import SpotifySettings


async def test_huerise_only_records_completed_failures_and_missed_alarms(monkeypatch):
    monkeypatch.setenv("DEMO_KEY", "demo")
    settings = HueriseSettings.model_validate(
        {"url": "https://example.org/hue/", "api_key_env": "DEMO_KEY"}
    )
    integration = create_huerise(settings)
    run = {
        "id": "run",
        "alarmId": "alarm",
        "alarmName": "Weekend",
        "finishedAt": "2026-03-01T04:05:06Z",
        "lastError": "bridge_unavailable",
        "status": "failed",
    }
    requests = []

    async def respond(_transport, request):
        requests.append(request)
        return httpx2.Response(
            200,
            json=[
                run,
                dict(run, id="2", status="missed"),
                dict(run, id="3", status="completed"),
                dict(run, id="4", finishedAt=None),
            ],
        )

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    batch = await _poll(integration.workers[0])

    (request,) = requests
    assert request.headers["Authorization"] == "Bearer demo"
    assert request.url.path == "/hue/api/v1/alarm-runs"
    failed, missed = batch.events
    assert failed.id == "run:failed"
    assert failed.type == "alarm.failed"
    assert failed.data["reason"] == "bridge_unavailable"
    assert missed.type == "alarm.missed"


async def test_rejected_mcp_credentials_leave_agent_online(
    tmp_path, monkeypatch, caplog
):
    monkeypatch.setenv("HUERISE_API_KEY", "test-token-for-mcp")
    requests = []

    async def reject(_transport, request):
        requests.append(request)
        return httpx2.Response(401)

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", reject)
    _, tools = build_integrations(tmp_path, {"huerise": {"url": "https://example.org"}})
    assert tools is not None
    model = ScriptedModel([call("integration_status"), reply("Ok")])
    host = cara_host(model, plugins=[tools], host_plugins=[ScriptedPrompts("Hallo")])
    async with asyncio.timeout(8):
        await run_channels(host)

    assert requests[0].url.path == "/api/v1/mcp/"
    assert requests[0].headers["Authorization"] == "Bearer test-token-for-mcp"
    (result,) = [m for m in model.requests[-1].messages if isinstance(m, ToolMessage)]
    assert not result.is_error
    assert "tools unavailable" in result.text
    assert "test-token-for-mcp" not in result.text + caplog.text


async def test_spotify_resumes_at_newest_play_across_pages(monkeypatch):
    monkeypatch.setenv("SPOTIFY_ACCESS_TOKEN", "test-token")
    monkeypatch.setenv("SPOTIFY_TOKEN_SCOPES", "user-read-recently-played")
    monkeypatch.setenv("SPOTIFY_TOKEN_EXPIRES_AT", "4102444800")
    settings = SpotifySettings.model_validate({"history": {"enabled": True}})
    integration = create_spotify(settings)
    track = {
        "type": "track",
        "id": "song",
        "name": "Home",
        "artists": [{"type": "artist", "name": "Jana"}],
    }
    newest = "2026-04-04T10:00:00.789Z"
    requests = []

    async def respond(_transport, request):
        requests.append(request)
        if len(requests) == 1:
            return httpx2.Response(
                200,
                json={
                    "items": [{"track": track, "played_at": newest}],
                    "next": "https://api.spotify.com/v1/me/player/recently-played?before=456",
                },
            )
        return httpx2.Response(
            200, json={"items": [{"track": track, "played_at": "2026-04-04T09:00:00Z"}]}
        )

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    batch = await _poll(integration.workers[0], cursor="123")

    first, second = requests
    assert first.url.params["after"] == "123"
    assert second.url.params["before"] == "456"
    assert batch.cursor == str(int(datetime.fromisoformat(newest).timestamp() * 1000))
    recent, earlier = batch.events
    assert recent.id != earlier.id
    assert recent.type == "track.played"
    assert recent.data["artist"] == "Jana"
    assert recent.data["track"] == "Home"


class _Batch:
    def __init__(self, cursor: str | None) -> None:
        self.cursor = cursor
        self.events: list[Event] = []
        self.ready = asyncio.Event()

    async def append(
        self, events: Sequence[Event], *, cursor: str | None = None
    ) -> None:
        self.events.extend(events)
        self.cursor = cursor
        self.ready.set()


async def _poll(worker: Worker, *, cursor: str | None = None) -> _Batch:
    batch = _Batch(cursor)
    async with asyncio.timeout(5), in_background(worker.run(batch)):
        await batch.ready.wait()
    return batch
