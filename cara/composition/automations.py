from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from harnessed import Plugin, Service

from cara.automations import (
    Automations,
    AutomationStore,
    AutomationTools,
    BackgroundTasks,
    RoomTriggers,
    RoomTriggerTools,
    Scheduler,
)
from cara.automations.alarms import AlarmPlanner, AlarmTools
from cara.automations.heartbeat import Heartbeat, HeartbeatChecks, HeartbeatTools
from cara.home.presence import room_sensors
from cara.settings import CaraSettings
from cara.situation import RoomRouting
from cara.tasks.codex import CodexTasks


@dataclass(frozen=True, slots=True)
class AutomationPlugins:
    host_plugins: tuple[Plugin, ...]
    tools: tuple[Plugin, ...]
    room_entered: Callable[[str], None]


def build_automation_plugins(
    root: Path,
    settings: CaraSettings,
    rooms: RoomRouting | None,
    *,
    enable_heartbeat: bool,
    enable_sensors: bool,
) -> AutomationPlugins:
    automation_store = AutomationStore(root / "automations.sqlite3")
    codex_tasks = CodexTasks(settings.codex, root / "codex")
    scheduler = Scheduler(
        automation_store,
        settings.automations,
        task_workers=codex_tasks,
        room_routing=rooms,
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
    room_ids = {sensor.room for sensor in room_sensors(settings.rooms)}
    if enable_sensors and room_ids:
        trigger_tools = RoomTriggerTools(tuple(sorted(room_ids)))
        room_triggers = Service(RoomTriggers, scheduler.room_triggers)
        tools.extend((room_triggers, trigger_tools))
    heartbeat = (
        _heartbeat(settings, automation_store, root) if enable_heartbeat else None
    )
    if heartbeat is not None:
        heartbeat_checks = HeartbeatChecks(heartbeat)
        heartbeat_tools = HeartbeatTools()
        host_plugins.append(heartbeat_checks)
        heartbeat_service = Service(Heartbeat, heartbeat)
        tools.extend((heartbeat_service, heartbeat_tools))
    return AutomationPlugins(
        tuple(host_plugins), tuple(tools), scheduler.room_triggers.room_entered
    )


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
