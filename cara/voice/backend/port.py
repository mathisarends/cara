from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from cara.audio import AudioFormat, AudioFrame

from .models import (
    BackendAudio,
    BackendEvent,
    Interruption,
    StartedTurn,
    StartTurn,
    TurnRef,
)


class VoiceBackend(ABC):
    """Runs conversations and streams assistant audio to the voice runtime."""

    @property
    def speech_prebuffer_seconds(self) -> float:
        return 0.75

    @property
    @abstractmethod
    def input_format(self) -> AudioFormat: ...

    @property
    @abstractmethod
    def output_format(self) -> AudioFormat: ...

    @abstractmethod
    def events(self) -> AsyncIterator[BackendEvent]:
        """Yield lifecycle events until the session closes.

        The stream ends after yielding :class:`SessionClosed`; ending without
        it means the connection was lost.
        """

    @abstractmethod
    def output_audio(self) -> AsyncIterator[BackendAudio]:
        """Yield assistant audio in :attr:`output_format`.

        The first item of a turn starts its response, so audio never arrives
        for a response that has not started.
        """

    @abstractmethod
    async def start_turn(self, request: StartTurn) -> StartedTurn:
        """Start a turn, raising ``TurnAlreadyActiveError`` if one is active."""

    @abstractmethod
    async def start_assistant_turn(
        self,
        prompt: str,
        *,
        room_id: str | None = None,
        follow_up: bool = True,
        verbatim: bool = False,
    ) -> StartedTurn:
        """Start a turn without user input in which the assistant answers ``prompt``.

        Raises ``TurnAlreadyActiveError`` if a turn is active, including a
        follow-up turn that still listens for the user.
        """

    @abstractmethod
    async def send_input(self, turn: TurnRef, frame: AudioFrame) -> None: ...

    @abstractmethod
    async def end_input(self, turn: TurnRef, next_sequence: int) -> None: ...

    @abstractmethod
    async def interrupt(self, turn: TurnRef, interruption: Interruption | None) -> None:
        """Stop the turn; ``interruption`` says how, None when the user did not speak.

        A turn the user spoke over keeps the conversation going, and the
        conversation learns which part of the response they heard.
        """

    @abstractmethod
    async def playback_completed(
        self, turn: TurnRef, *, follow_up_room: str | None = None
    ) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...
