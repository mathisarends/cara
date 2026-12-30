import asyncio
import logging

from cara.audio import AudioReader
from cara.voice.backend import TurnRef, VoiceBackend

from .speech_gate import SpeechGate

logger = logging.getLogger(__name__)


class TurnInputUploader:
    def __init__(
        self,
        backend: VoiceBackend,
        turn: TurnRef,
        reader: AudioReader,
        *,
        max_echo_confidence: float,
        end_after: float | None = None,
        speech_gate: SpeechGate | None = None,
    ) -> None:
        if not 0.0 < max_echo_confidence <= 1.0:
            raise ValueError("max_echo_confidence must be within (0, 1]")
        self._backend = backend
        self._turn = turn
        self._reader = reader
        self._max_echo_confidence = max_echo_confidence
        self._end_after = end_after
        self._speech_gate = speech_gate

    async def run(self) -> None:
        last_sequence = -1
        deadline = asyncio.timeout(self._end_after)
        try:
            async with deadline:
                async for frame in self._reader:
                    last_sequence = frame.sequence
                    if frame.echo_confidence >= self._max_echo_confidence:
                        if self._speech_gate is not None:
                            self._speech_gate.skip_echo()
                        logger.debug(
                            "Suppressing input frame %d classified as playback echo "
                            "(confidence=%.2f)",
                            frame.sequence,
                            frame.echo_confidence,
                        )
                        continue
                    if self._speech_gate is None:
                        await self._backend.send_input(self._turn, frame)
                    else:
                        for accepted in self._speech_gate.accept(frame):
                            await self._backend.send_input(self._turn, accepted)
        except TimeoutError:
            if not deadline.expired():
                raise
        finally:
            await self._reader.aclose()
        await self._backend.end_input(self._turn, last_sequence + 1)
