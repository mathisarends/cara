from typing import Annotated

from harnessed import Plugin, hook, needs, tool
from harnessed.hooks import Next, PreStep, StepDecision
from harnessed.models import UserMessage
from pydantic import Field

from cara.agent import ISOLATED_TURN

from .heartbeat import Heartbeat
from .models import (
    HeartbeatStatus,
    Notice,
)
from .tool_arguments import resolve_time

_HEARTBEAT_INSTRUCTIONS = (
    "On a regular schedule you run a silent check in the background that "
    "works through HEARTBEAT.md in your workspace and looks at reminders and "
    "routines that went wrong. Add a line to HEARTBEAT.md when you promise to "
    "follow up on something, or when the user asks you to keep an eye on "
    "something without a fixed time: what to check, how, and until when. For "
    "a fixed time, use remind instead. The check never speaks. What it finds "
    "reaches you as a <heartbeat_notice> message, which does not come from the "
    "user. Mention a notice briefly once you have answered what the user said; "
    "skip it if it no longer matters. A message that starts with [Heartbeat] "
    "is that check. Use pause_heartbeat when the user wants no checks for a "
    "while."
)


class HeartbeatTools(Plugin):
    """Let Cara pause her scheduled checks and hear what they found."""

    _heartbeat = needs(Heartbeat)

    def instructions(self) -> str:
        return _HEARTBEAT_INSTRUCTIONS

    @hook(PreStep)
    async def _show_notices(
        self, event: PreStep, next_: Next[StepDecision]
    ) -> StepDecision:
        # A background turn would take the notices before the user hears them.
        if not ISOLATED_TURN.get():
            notices = await self._heartbeat.take_notices()
            if notices:
                # One message per step: a newer observation from the same
                # source replaces one the model has not seen yet.
                message = _notices_message(notices)
                event.session.observe(message, source="heartbeat_notices")
        return await next_()

    @tool(readonly=True)
    async def heartbeat_status(self) -> HeartbeatStatus:
        """Show when your last and next check are and whether checks are paused."""
        return self._heartbeat.status()

    @tool
    async def pause_heartbeat(
        self,
        for_minutes: Annotated[float, Field(gt=0)] | None = None,
        until: str | None = None,
    ) -> HeartbeatStatus:
        """Skip your scheduled checks for for_minutes or until a local time.

        Give exactly one of for_minutes and until. until is an ISO 8601 date
        and time such as 2026-12-03T07:30; without an offset it is the
        device's local time.
        """
        paused_until = resolve_time(
            for_minutes, until, parameters="for_minutes and until"
        )
        return self._heartbeat.pause(paused_until)

    @tool
    async def resume_heartbeat(self) -> HeartbeatStatus:
        """Run your scheduled checks again after a pause."""
        return self._heartbeat.resume()


def _notices_message(notices: list[Notice]) -> UserMessage:
    tags = []
    for notice in notices:
        found_at = notice.created_at.strftime("%Y-%m-%d %H:%M")
        tag = f'<heartbeat_notice found="{found_at}">{notice.text}</heartbeat_notice>'
        tags.append(tag)
    text = "\n".join(tags)
    return UserMessage(text)
