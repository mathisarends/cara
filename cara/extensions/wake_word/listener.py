import logging
import math
import time
from collections.abc import AsyncIterator

from wakewordkit import AudioFormat as DetectorAudioFormat
from wakewordkit import CustomWakeWord, WakeWord, WakeWordDetector

from cara.audio import AudioOverrunError, BufferedAudioInput
from cara.voice import WakeWordDetection

from .models import WakeWordSettings

logger = logging.getLogger(__name__)

_WAKE_WORD_PHRASES = {
    WakeWord.ALEXA: "alexa",
    WakeWord.HEY_JARVIS: "hey jarvis",
    WakeWord.HEY_MYCROFT: "hey mycroft",
    WakeWord.HEY_MARVIN: "hey marvin",
}


class WakeWordListener:
    def __init__(
        self,
        buffered_audio_input: BufferedAudioInput,
        *,
        settings: WakeWordSettings,
    ) -> None:
        self._buffered_audio_input = buffered_audio_input
        self._max_echo_confidence = settings.max_echo_confidence
        self._phrase = _phrase(settings.wake_word)
        self._detector = WakeWordDetector(
            settings.wake_word,
            threshold=settings.sensitivity,
            cooldown=settings.cooldown,
        )
        # Chunks, not seconds: wall-clock time can balloon relative to audio
        # content when something else stalls the event loop (e.g. a blocking
        # HTTP call), which would let a cooldown measured in wall-clock time
        # expire early and let the same utterance's tail re-trigger.
        self._cooldown_chunks = max(
            1, math.ceil(settings.cooldown / buffered_audio_input.chunk_seconds)
        )
        self._last_detection_sequence: int | None = None
        self._last_yield_at: float | None = None

    @property
    def phrase(self) -> str:
        return self._phrase

    async def detections(self) -> AsyncIterator[WakeWordDetection]:
        skipping_echo = False
        while self._buffered_audio_input.is_running:
            reader = await self._buffered_audio_input.open_reader()
            try:
                async for frame in reader:
                    if frame.echo_confidence >= self._max_echo_confidence:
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

    def _is_past_cooldown(self, sequence: int) -> bool:
        if (
            self._last_detection_sequence is not None
            and sequence - self._last_detection_sequence < self._cooldown_chunks
        ):
            return False
        self._last_detection_sequence = sequence
        return True


def _phrase(wake_word: WakeWord | CustomWakeWord) -> str:
    match wake_word:
        case WakeWord():
            return _WAKE_WORD_PHRASES[wake_word]
        case CustomWakeWord():
            return wake_word.name.replace("_", " ")
