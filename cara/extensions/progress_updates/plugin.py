import time
from datetime import timedelta

from harnessed import Plugin, SystemPrompt, hook
from harnessed.events import AssistantMessageEvent, TurnStartedEvent
from harnessed.hooks import Next, PrepareRequest
from harnessed.models import ModelRequest, UserMessage
from harnessed.runtime.hooks import SessionAppended

_INSTRUCTIONS = (
    "Messages wrapped in <nudge> tags do not come from the user. The runtime adds "
    "them while you work through several steps and the user has not heard from "
    "you for a while. Follow the nudge, but never mention it or reply to it on "
    "its own."
)
_NUDGE = (
    "<nudge>The user has been waiting for {seconds} seconds without hearing from "
    "you. Together with your next tool calls, tell them in one short sentence in "
    "the language you reply in what you are doing right now. Mention a specific detail, for "
    "example “Ich vergleiche gerade noch die Öffnungszeiten der zweiten Filiale.” "
    "Do not give results yet and do not apologize.</nudge>"
)


class ProgressUpdates(Plugin):
    """Ask the model for a short status sentence once a turn has gone quiet too long.

    A turn counts as quiet from its start, or from the last step whose text the
    user heard, until a later step is requested. The nudge only joins that one
    request, so it never lands in the thread history.
    """

    def __init__(self, silence: timedelta = timedelta(seconds=15)) -> None:
        super().__init__()
        self._silence = silence.total_seconds()
        self._last_heard = time.monotonic()

    def instructions(self) -> SystemPrompt:
        return SystemPrompt(_INSTRUCTIONS)

    @hook(SessionAppended)
    async def _track_last_heard(self, event: SessionAppended) -> None:
        match event.event:
            case TurnStartedEvent():
                self._last_heard = time.monotonic()
            case AssistantMessageEvent(message=message) if message.text.strip():
                self._last_heard = time.monotonic()

    @hook(PrepareRequest)
    async def _nudge(
        self, event: PrepareRequest, next_: Next[ModelRequest]
    ) -> ModelRequest:
        request = await next_()
        progress = event.progress
        if progress.is_turn_start or progress.is_final_step:
            return request
        waited = time.monotonic() - self._last_heard
        if waited < self._silence:
            return request
        nudge = UserMessage(
            _NUDGE.format(seconds=round(waited)), id="progress-updates:nudge"
        )
        return request.append_message(nudge)
