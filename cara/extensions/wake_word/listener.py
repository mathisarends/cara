import asyncio
import logging
import math
import time
from collections.abc import AsyncIterator

from wakewordkit import AudioFormat as DetectorAudioFormat

from cara.audio import AudioOverrunError, BufferedAudioInput
from cara.voice import WakeWordDetection

from .models import WakeWordSettings
from .switchable import SwitchableWakeWord, create_detector

logger = logging.getLogger(__name__)


class WakeWordListener:
    """Detects the wake word on one microphone.

    It follows ``switchable_wake_word``: when the settings change, the next
    frame goes to a detector for the new wake word.
    """

    def __init__(
        self,
        buffered_audio_input: BufferedAudioInput,
        *,
        switchable_wake_word: SwitchableWakeWord,
    ) -> None:
        self._buffered_audio_input = buffered_audio_input
        self._switchable_wake_word = switchable_wake_word
        self._settings = switchable_wake_word.settings
        self._detector = create_detector(self._settings)
        self._cooldown_chunks = self._audio_chunks_lasting(self._settings.cooldown)
        self._last_detection_sequence: int | None = None
        self._last_yield_at: float | None = None

    @property
    def phrase(self) -> str:
        return self._settings.wake_word.phrase

    async def detections(self) -> AsyncIterator[WakeWordDetection]:
        skipping_echo = False
        while self._buffered_audio_input.is_running:
            reader = await self._buffered_audio_input.open_reader()
            try:
                async for frame in reader:
                    settings = self._switchable_wake_word.settings
                    if settings is not self._settings:
                        await self._switch(settings)
                    if frame.echo_confidence >= settings.max_echo_confidence:
                        if not skipping_echo:
                            self._detector.reset()
                        skipping_echo = True
                        continue
                    skipping_echo = False
                    before = time.monotonic()
                    detection = await self._detector.process(
                        frame.pcm,
                        format=DetectorAudioFormat(
                            sample_rate=self._buffered_audio_input.sample_rate,
                            channels=self._buffered_audio_input.channels,
                            sample_format="pcm_s16le",
                        ),
                    )
                    after = time.monotonic()
                    if detection is not None and self._is_past_cooldown(frame.sequence):
                        now = time.monotonic()
                        gap = (
                            None
                            if self._last_yield_at is None
                            else now - self._last_yield_at
                        )
                        logger.debug(
                            "Wake-word candidate sequence=%d score=%.2f "
                            "gap_since_last=%s process_latency=%.3fs",
                            frame.sequence,
                            detection.score,
                            f"{gap:.3f}s" if gap is not None else "n/a",
                            after - before,
                        )
                        self._last_yield_at = now
                        yield WakeWordDetection(
                            sequence=frame.sequence,
                            score=detection.score,
                            name=detection.name,
                        )
            except AudioOverrunError:
                logger.warning(
                    "Wake-word reader overran the audio buffer; resetting detector"
                )
                self._detector.reset()
            finally:
                await reader.aclose()

    async def _switch(self, settings: WakeWordSettings) -> None:
        self._detector = await asyncio.to_thread(create_detector, settings)
        self._settings = settings
        self._cooldown_chunks = self._audio_chunks_lasting(settings.cooldown)
        logger.debug('Detector switched to "%s"', settings.wake_word.phrase)

    def _is_past_cooldown(self, sequence: int) -> bool:
        if (
            self._last_detection_sequence is not None
            and sequence - self._last_detection_sequence < self._cooldown_chunks
        ):
            return False
        self._last_detection_sequence = sequence
        return True

    def _audio_chunks_lasting(self, seconds: float) -> int:
        # Chunks, not seconds: wall-clock time can balloon relative to audio
        # content when something else stalls the event loop (e.g. a blocking
        # HTTP call), which would let a cooldown measured in wall-clock time
        # expire early and let the same utterance's tail re-trigger.
        chunk_seconds = self._buffered_audio_input.chunk_seconds
        return max(1, math.ceil(seconds / chunk_seconds))
