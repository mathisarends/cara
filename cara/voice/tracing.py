from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from harnessed.kernel import Key

from .recording import RecordingRole


@dataclass(frozen=True, slots=True)
class VoiceTurnStart:
    """What is known when a voice turn begins."""

    turn_id: UUID
    # Null for a turn the assistant starts itself, such as a reminder.
    conversation_id: UUID | None
    room_id: str | None
    initiated_by: RecordingRole


class VoiceTurnTrace(Protocol):
    """The trace of one voice turn, from the user's speech to the spoken answer.

    The agent's turns that the voice turn starts become part of this trace.
    """

    @property
    def trace_id(self) -> str | None:
        """The trace's ID, to find it from elsewhere, such as a recording."""
        ...

    def heard(self, transcript: str, *, speaker: str | None) -> None:
        """Note what the recognizer understood and who spoke."""
        ...

    def answered_in(self, thread_id: str) -> None:
        """Note the thread the answer belongs to."""
        ...

    def recorded(self, role: RecordingRole, location: str, text: str) -> None:
        """Note where one side's audio is stored and the text it carries."""
        ...


class VoiceTracer(Protocol):
    def voice_turn(
        self, start: VoiceTurnStart
    ) -> AbstractContextManager[VoiceTurnTrace]:
        """Trace the voice turn that runs while the context is open."""
        ...


class UntracedVoiceTurns(VoiceTracer):
    """Keeps no trace; used while tracing is off."""

    def voice_turn(
        self, start: VoiceTurnStart
    ) -> AbstractContextManager[VoiceTurnTrace]:
        untraced = _UntracedTurn()
        return nullcontext(untraced)


VOICE_TRACER = Key[VoiceTracer]("cara.voice.tracer")


class _UntracedTurn(VoiceTurnTrace):
    @property
    def trace_id(self) -> str | None:
        return None

    def heard(self, transcript: str, *, speaker: str | None) -> None:
        pass

    def answered_in(self, thread_id: str) -> None:
        pass

    def recorded(self, role: RecordingRole, location: str, text: str) -> None:
        pass
