from dataclasses import dataclass
from pathlib import Path

from harnessed import Plugin

from cara.agent import run_channels
from cara.runtime import WorkerSupervisor
from cara.settings import load_settings

from .automations import build_automation_plugins
from .conversations import build_conversation_host
from .devices import build_device_routing
from .home import build_home_channel
from .integrations import build_integrations
from .plugins import present_plugins
from .workspace import build_workspace


@dataclass(frozen=True, slots=True)
class CaraHost:
    plugins: tuple[Plugin, ...]
    supervisor: WorkerSupervisor

    async def run(self) -> None:
        async with self.supervisor.running():
            await run_channels(self.plugins)


def create_host() -> CaraHost:
    root = Path.home() / ".cara"
    settings = load_settings(root / "cara.yml")
    workspace = build_workspace(root, settings)
    devices = build_device_routing(root, settings)
    automations = build_automation_plugins(root, settings, devices.rooms)
    supervisor, integration_tools = build_integrations(root, settings.integrations)
    conversation_host = build_conversation_host(
        settings,
        workspace,
        devices,
        automation_tools=automations.tools,
        integration_tools=integration_tools,
    )
    channel = build_home_channel(settings, workspace, devices)
    plugins: list[Plugin | None] = [
        conversation_host,
        *channel.services,
        *automations.host_plugins,
        devices.video.recording,
        channel.turns,
        workspace.tracing.runtime_tracer() if workspace.tracing is not None else None,
    ]
    return CaraHost(tuple(present_plugins(plugins)), supervisor)
