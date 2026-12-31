import asyncio
from datetime import UTC, datetime, timedelta

from doubles import ScriptedPrompts, cara_host, user_texts
from harnessed import Agent, Plugin, PluginScope, tool
from harnessed.models import ToolMessage
from harnessed.testing import ScriptedModel, call, reply

from cara.agent import IsolatedTurns, run_channels
from cara.composition.integrations import build_integrations
from cara.integrations import Event, EventWriter, Integration
from cara.runtime import IntegrationTools, WorkerSupervisor, tools as runtime_tools
from cara.timeline import Timeline


class RecoveringWorker:
    name = "reconnect"

    def __init__(self) -> None:
        self.recovered = asyncio.Event()
        self.stopped = asyncio.Event()

    async def run(self, events: EventWriter) -> None:
        if events.cursor is None:
            await events.append([], cursor="saved")
            raise ConnectionError("private credentials")
        await events.append([])
        self.recovered.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.stopped.set()


async def test_worker_restarts_from_checkpoint_and_stops_with_host(tmp_path, caplog):
    supervisor = WorkerSupervisor(Timeline(tmp_path / "events.db"))
    worker = RecoveringWorker()
    supervisor.register("source", worker)

    async with asyncio.timeout(5), supervisor.running():
        await worker.recovered.wait()
        assert supervisor.status() == {"source/reconnect": "running"}

    assert worker.stopped.is_set()
    assert "ConnectionError" in caplog.text
    assert "private credentials" not in caplog.text


class OfflineTools(Plugin):
    async def setup(self, scope: PluginScope) -> None:
        raise ConnectionError("private credentials")


class AvailableTools(Plugin):
    @tool(description="Return a fixed result.", readonly=True)
    async def online(self) -> str:
        return "still available"


async def test_broken_plugin_does_not_close_session_or_disable_other_tools(
    tmp_path, caplog
):
    timeline = Timeline(tmp_path / "events.db")
    tools = IntegrationTools(
        (
            Integration("broken", plugins=(OfflineTools(),)),
            Integration("other", plugins=(AvailableTools(),)),
        ),
        {},
        WorkerSupervisor(timeline),
        timeline,
    )
    model = ScriptedModel([call("online"), call("integration_status"), reply("Ok")])
    await _talk(tools, model)
    results = _results(model)
    assert "still available" in results[0]
    assert "broken" in results[1]
    assert "unavailable" in results[1]
    assert "private credentials" not in str(results) + str(
        user_texts(model.requests[0])
    )
    assert "integration:broken:0 tools unavailable" in caplog.text


async def test_bad_settings_or_missing_provider_are_local_to_the_integration(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("HUERISE_API_KEY", raising=False)
    _, tools = build_integrations(
        tmp_path,
        {
            "huerise": {"url": "http://localhost"},
            "unknown": {},
            "spotify": {"history": {"interval_seconds": 0}},
        },
    )
    assert tools is not None
    model = ScriptedModel([call("integration_status"), reply("Ok")])
    await _talk(tools, model)
    (status,) = _results(model)
    assert "MissingApiKeyError" in status
    assert "no installed provider" in status
    assert "ValidationError" in status


async def test_only_recent_failures_reach_next_regular_conversation_once(
    tmp_path, monkeypatch
):
    now = datetime(2026, 12, 1, tzinfo=UTC)

    class VirtualDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(runtime_tools, "datetime", VirtualDatetime)
    timeline = Timeline(tmp_path / "events.db")
    tools = IntegrationTools(
        (Integration("clock"), Integration("music")),
        {},
        WorkerSupervisor(timeline),
        timeline,
    )
    failed = Event("1", "alarm.failed", now, {"reason": "bridge_unavailable"})
    old = Event("2", "alarm.missed", now - timedelta(days=2), {})
    await timeline.append("clock", "runs", [failed, old])
    await timeline.append("music", "history", [Event("3", "track.played", now, {})])
    await timeline.append("disabled", "runs", [failed])

    isolated = ScriptedModel([reply("Ok")])
    await IsolatedTurns(Agent(model=isolated, plugins=[tools])).run("Hallo")
    assert user_texts(isolated.requests[0]) == ["Hallo"]

    first = ScriptedModel(
        [call("list_integration_events", source="clock"), reply("Ok")]
    )
    await _talk(tools, first)
    greeting, notice = user_texts(first.requests[0])
    assert greeting == "Hallo"
    assert "clock alarm.failed" in notice
    assert "missed" not in notice
    assert "music" not in notice
    assert "disabled" not in notice
    assert "bridge_unavailable" in _results(first)[0]

    await timeline.append("clock", "runs", [failed])
    later = ScriptedModel(
        [call("list_integration_events", source="disabled"), reply("Ok")]
    )
    await _talk(tools, later)
    assert user_texts(later.requests[0]) == ["Hallo"]
    assert "Unknown or disabled" in _results(later)[0]


async def _talk(tools: IntegrationTools, model: ScriptedModel) -> None:
    host = cara_host(model, plugins=[tools], host_plugins=[ScriptedPrompts("Hallo")])
    await run_channels(host)


def _results(model: ScriptedModel) -> list[str]:
    return [m.text for m in model.requests[-1].messages if isinstance(m, ToolMessage)]
