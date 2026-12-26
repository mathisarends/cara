from harnessed.tracing import Span

from cara.voice.backends import TurnRef

from .recognition import TurnMicrophone
from .reply import EarlyReply, Reply
from .timeline import SpeechTimeline


class UserTurn:
    def __init__(
        self,
        ref: TurnRef,
        microphone: TurnMicrophone,
        timeline: SpeechTimeline,
        *,
        span: Span,
    ) -> None:
        self.ref = ref
        self.microphone = microphone
        self.timeline = timeline
        self.span = span
        self._early_reply: EarlyReply | None = None
        self._reply: Reply | None = None

    def expect(self, early_reply: EarlyReply) -> None:
        self._early_reply = early_reply

    def answer_with(self, reply: Reply) -> None:
        self._reply = reply

    async def release(self) -> None:
        self.microphone.close()
        reply = self._reply
        if self._early_reply is not None:
            await self._early_reply.withdraw()
        if reply is not None:
            await reply.cancel_acknowledgement()
