from dataclasses import dataclass
from pathlib import Path

from harnessed import Plugin

from cara.extensions.automations import (
    AlarmTools,
    Automations,
    AutomationStore,
    AutomationTools,
    Heartbeat,
    HeartbeatTools,
    Scheduler,
)
from cara.extensions.codex import CodexTasks
from cara.settings import CaraSettings
from cara.situation import RoomRouting


@dataclass(frozen=True, slots=True)
class AutomationPlugins:
    host_plugin: Automations
    tools: tuple[Plugin, ...]


def build_automation_plugins(
    root: Path,
    settings: CaraSettings,
    rooms: RoomRouting | None,
    *,
    enable_heartbeat: bool,
) -> AutomationPlugins:
    automation_store = AutomationStore(root / "automations.sqlite3")
    # Background tasks run on Codex, in folders and worktrees of their own.
    codex_tasks = CodexTasks(settings.codex, root / "codex")
    scheduler = Scheduler(
        automation_store, settings.automations, task_workers=codex_tasks
    )
    # A chat leaves the hourly heartbeat checks to Cara at home.
    heartbeat = (
        _heartbeat(settings, automation_store, root) if enable_heartbeat else None
    )
    automation_tools = AutomationTools(rooms, workspaces=codex_tasks.workspaces)
    alarm_tools = AlarmTools(rooms)
    tools: list[Plugin] = [automation_tools, alarm_tools]
    if heartbeat is not None:
        heartbeat_tools = HeartbeatTools()
        tools.append(heartbeat_tools)
    host_plugin = Automations(scheduler, heartbeat)
    session_tools = tuple(tools)
    return AutomationPlugins(host_plugin, session_tools)


def _heartbeat(
    settings: CaraSettings, automation_store: AutomationStore, root: Path
) -> Heartbeat | None:
    heartbeat_schedule = settings.automations.heartbeat_schedule
    if heartbeat_schedule is None:
        return None
    return Heartbeat(
        automation_store,
        heartbeat_schedule,
        root / "HEARTBEAT.md",
        root / "heartbeat.json",
    )
