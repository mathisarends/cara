from dataclasses import dataclass
from pathlib import Path

from harnessed import Plugin, Service

from cara.extensions.automations import (
    AlarmPlanner,
    AlarmTools,
    Automations,
    AutomationStore,
    AutomationTools,
    BackgroundTasks,
    Scheduler,
)
from cara.extensions.codex import CodexTasks
from cara.extensions.heartbeat import Heartbeat, HeartbeatChecks, HeartbeatTools
from cara.settings import CaraSettings
from cara.situation import RoomRouting


@dataclass(frozen=True, slots=True)
class AutomationPlugins:
    # The heartbeat follows the automations, whose store it reads.
    host_plugins: tuple[Plugin, ...]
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
    automations = Automations(scheduler)
    automation_tools = AutomationTools(rooms, workspaces=codex_tasks.workspaces)
    alarm_tools = AlarmTools(rooms)
    host_plugins: list[Plugin] = [automations]
    tools: list[Plugin] = [
        Service(Scheduler, scheduler),
        Service(AlarmPlanner, scheduler.alarm_planner),
        Service(BackgroundTasks, scheduler.background_tasks),
        automation_tools,
        alarm_tools,
    ]
    # A chat leaves the hourly heartbeat checks to Cara at home.
    heartbeat = (
        _heartbeat(settings, automation_store, root) if enable_heartbeat else None
    )
    if heartbeat is not None:
        heartbeat_checks = HeartbeatChecks(heartbeat)
        heartbeat_tools = HeartbeatTools()
        host_plugins.append(heartbeat_checks)
        heartbeat_service = Service(Heartbeat, heartbeat)
        tools.extend((heartbeat_service, heartbeat_tools))
    return AutomationPlugins(tuple(host_plugins), tuple(tools))


def _heartbeat(
    settings: CaraSettings, automation_store: AutomationStore, root: Path
) -> Heartbeat | None:
    schedule = settings.heartbeat.schedule
    if schedule is None:
        return None
    return Heartbeat(
        automation_store,
        schedule,
        root / "HEARTBEAT.md",
        root / "heartbeat.json",
    )
