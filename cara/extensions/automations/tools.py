from typing import Annotated

from harnessed import Plugin, needs, tool
from harnessed.tools import ToolError
from pydantic import Field

from cara.situation import RoomRouting

from .background_tasks import BackgroundTasks
from .models import (
    Automation,
    AutomationStatus,
    TaskProgress,
)
from .scheduler import Scheduler
from .tool_arguments import destination_room, resolve_time

_INSTRUCTIONS = (
    "You can schedule automations. Use remind when the user wants to be "
    "reminded of something once, and schedule_routine for something that "
    "should happen repeatedly, such as a morning briefing. Tell the user the "
    "time the tool resolved. Use start_background_task for work that takes "
    "longer than the user should wait in a conversation, such as thorough "
    "research, comparing many sources or changing code in a workspace, and "
    "whenever the user asks you to look into something and get back to them. "
    "Answer the rest of the request "
    "right away and say that you will report back; do not wait for the task. "
    "When the user changes, answers or follows up on a background task, pass "
    "their words on with message_background_task; a follow-up on a finished "
    "task continues with what it already found. When they ask how far a task "
    "is, use background_task_progress. "
    "A message that starts with [Automation] comes from your scheduler, not "
    "from the user: follow it, and do not thank the user for it."
)
_WORKSPACES = (
    "Background tasks can work in these workspaces: {workspaces}. Pass the "
    "workspace when the task concerns one of them; changes stay on a branch "
    "of their own for the user to review."
)


class AutomationTools(Plugin):
    """Let Cara schedule reminders and routines and hand off background tasks.

    ``workspaces`` names the workspaces that background tasks can work in.
    """

    _scheduler = needs(Scheduler)
    _background_tasks = needs(BackgroundTasks)

    def __init__(
        self,
        room_routing: RoomRouting | None = None,
        *,
        workspaces: tuple[str, ...] = (),
    ) -> None:
        super().__init__()
        self._room_routing = room_routing
        self._workspaces = workspaces

    def instructions(self) -> str:
        workspaces = self._workspaces
        if not workspaces:
            return _INSTRUCTIONS
        listed = ", ".join(workspaces)
        return f"{_INSTRUCTIONS} {_WORKSPACES.format(workspaces=listed)}"

    @tool(
        description=(
            "Remind the user of message once, in in_minutes or at a local time.\n\n"
            "Give exactly one of in_minutes and at. at is an ISO 8601 date and "
            "time such as 2026-12-03T07:30; without an offset it is the device's "
            "local time. When the reminder is due, you tell the user in the "
            "current thread."
        )
    )
    async def remind(
        self,
        message: str,
        in_minutes: Annotated[float, Field(gt=0)] | None = None,
        at: str | None = None,
        room_id: str | None = None,
    ) -> Automation:
        due_at = resolve_time(in_minutes, at)
        destination = destination_room(self._room_routing, room_id)
        return await self._scheduler.remind(message, due_at, room_id=destination)

    @tool(
        description=(
            "Carry out instruction repeatedly on a cron schedule.\n\n"
            "cron has five fields: minute, hour, day of month, month and weekday, "
            'for example "30 7 * * 1-5" for weekdays at 7:30. timezone is an IANA '
            "name and defaults to the device's. Each run is a separate background "
            "turn with your tools; afterwards you tell the user its result. A run "
            "cannot ask the user anything, so settle open details such as the "
            "place first and write them into instruction."
        )
    )
    async def schedule_routine(
        self,
        instruction: str,
        cron: str,
        timezone: str | None = None,
        room_id: str | None = None,
    ) -> Automation:
        try:
            destination = destination_room(self._room_routing, room_id)
            return await self._scheduler.add_routine(
                instruction, cron, timezone, room_id=destination
            )
        except ValueError as error:
            raise ToolError(str(error)) from error

    @tool(
        description=(
            "Hand task to a background worker and return at once.\n\n"
            "The worker is a coding agent that starts right away and knows nothing "
            "of this conversation. Give it a complete brief with the goal, what "
            "you already know and what the result should contain. It can search "
            "the web, run programs and change files. Give workspace when the task "
            "concerns one of the named workspaces. It can ask the user a question "
            "through you. It cannot speak or schedule anything. When it is done, "
            "tell the user its result in the current thread. The returned ID is "
            "for message_background_task, background_task_progress and cancel_automation."
        )
    )
    async def start_background_task(
        self, task: str, workspace: str | None = None, room_id: str | None = None
    ) -> Automation:
        if not task.strip():
            raise ToolError("A background task needs a task")
        try:
            destination = destination_room(self._room_routing, room_id)
            return await self._background_tasks.start_task(
                task, workspace=workspace, room_id=destination
            )
        except ValueError as error:
            raise ToolError(str(error)) from error

    @tool(
        description=(
            "Pass what the user said to a background task.\n\n"
            "While the task runs, message changes its work or answers the question "
            "it asked. Once it has finished, message is a follow-up: the task "
            "works on it with everything it found before and reports again. Pass "
            "the user's words with what they refer to, since the task does not "
            "hear this conversation."
        )
    )
    async def message_background_task(
        self, automation_id: str, message: str
    ) -> Automation:
        if not message.strip():
            raise ToolError("A message to a background task needs text")
        try:
            return await self._background_tasks.tell(automation_id, message)
        except ValueError as error:
            raise ToolError(str(error)) from error

    @tool(
        description=(
            "Show how far a background task is: its steps, latest tools and note, "
            "and an open question."
        ),
        readonly=True,
    )
    async def background_task_progress(self, automation_id: str) -> TaskProgress:
        progress = await self._background_tasks.progress(automation_id)
        if progress is None:
            raise ToolError(f"No background task has the ID {automation_id}")
        return progress

    @tool(
        description="List scheduled reminders, routines and alarms and running background tasks.",
        readonly=True,
    )
    async def list_automations(
        self, include_finished: bool = False
    ) -> list[Automation]:
        return await self._scheduler.automations(include_finished=include_finished)

    @tool(
        description="Cancel a scheduled reminder, routine or alarm, or stop a running background task."
    )
    async def cancel_automation(self, automation_id: str) -> Automation:
        automation = await self._scheduler.cancel(automation_id)
        if automation is None:
            raise ToolError(f"No automation has the ID {automation_id}")
        if automation.status is not AutomationStatus.CANCELLED:
            raise ToolError(
                f"Automation {automation_id} has already finished "
                f"({automation.status}), so there is nothing to cancel"
            )
        return automation
