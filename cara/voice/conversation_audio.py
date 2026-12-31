from collections.abc import Callable, Sequence
from typing import Protocol

from harnessed.kernel import Key

from cara.audio import AudioFormat, AudioFrame, BufferedAudioInput, PlayoutClock


class ConversationAudio(Protocol):
    """Receive one wake-word conversation without blocking the voice loop."""

    def listen(
        self,
        microphone: BufferedAudioInput,
        *,
        from_sequence: int | None,
        max_echo_confidence: float,
    ) -> Callable[[AudioFrame], None]: ...

    def reply(
        self, chunks: Sequence[bytes], audio_format: AudioFormat, clock: PlayoutClock
    ) -> None: ...

    def finish(self) -> None: ...


START_RECORDING = Key[Callable[[], ConversationAudio]]("cara.voice.start_recording")
