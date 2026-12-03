from harnessed import Plugin

from cara.extensions.automations import (
    Automations,
    AutomationStore,
    AutomationTools,
    Heartbeat,
    HeartbeatTools,
    Scheduler,
    TaskQuestions,
)

from .contribution import Contribution
from .core import Core


def automations(core: Core) -> Contribution:
    """Run reminders, routines, the heartbeat and the tasks Cara hands off."""
    automation_settings = core.settings.automations
    automation_store = AutomationStore(core.paths.automations)
    scheduler = Scheduler(automation_store, automation_settings)
    heartbeat = None
    conversation: list[Plugin] = [AutomationTools(scheduler, core.room_routing)]
    heartbeat_schedule = automation_settings.heartbeat_schedule
    if heartbeat_schedule is not None:
        heartbeat = Heartbeat(
            automation_store,
            heartbeat_schedule,
            core.paths.heartbeat_checklist,
            core.paths.heartbeat_state,
        )
        heartbeat_tools = HeartbeatTools(heartbeat)
        conversation.append(heartbeat_tools)
    return Contribution(
        runtime=(Automations(scheduler, heartbeat),),
        conversation=tuple(conversation),
        # A task reaches the user only with a question.
        task=(TaskQuestions(scheduler),),
    )
