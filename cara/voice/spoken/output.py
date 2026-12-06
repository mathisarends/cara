import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing

from harnessed.tracing import Span, traced

from cara.audio import AudioFormat
from cara.speech import SpeechSynthesis, starting_with
from cara.voice.recording import RecordingRole
from cara.voice.tracing import VOICE_FIRST_AUDIO_MS, VOICE_FIRST_TEXT_MS, record_spoken

from . import models
from .models import TurnRef
from .timeline import SpeechTimeline
from .turn_recording import TurnRecording

logger = logging.getLogger(__name__)


class SpokenOutput:
    """Synthesize one turn's phrases and mark the end of its audio stream."""

    def __init__(
        self,
        synthesizer: SpeechSynthesis,
        events: asyncio.Queue[models.BackendEvent],
        audio: asyncio.Queue[models.BackendAudio],
        start_recording: Callable[
            [TurnRef, RecordingRole, AudioFormat, Span], TurnRecording | None
        ],
    ) -> None:
        self._synthesizer = synthesizer
        self._events = events
        self._audio = audio
        self._start_recording = start_recording

    @traced
    async def speak(
        self,
        turn: TurnRef,
        phrases: AsyncIterator[str],
        started: float,
        turn_span: Span,
        *,
        timeline: SpeechTimeline | None = None,
    ) -> None:
        first = await anext(phrases, None)
        if first is None:
            end = models.BackendAudioEnd(turn)
            await self._audio.put(end)
            return
        self._events.put_nowait(models.AssistantTextStarted(turn))
        first_text_ms = elapsed_ms(started)
        logger.info("First speakable phrase after %.0f ms", first_text_ms)
        turn_span.set_attribute(VOICE_FIRST_TEXT_MS, round(first_text_ms))
        spoken: list[str] = []
        text = _collected(starting_with(first, phrases), spoken)
        if timeline is not None:
            text = timeline.spoken(text)
        recording = self._start_recording(
            turn, RecordingRole.ASSISTANT, self._synthesizer.output_format, turn_span
        )
        if recording is not None:
            text = recording.collect_text(text)
        audio = self._synthesizer.synthesize(text)
        first_audio = True
        completed = False
        try:
            async with aclosing(audio):
                async for pcm in audio:
                    if pcm:
                        if first_audio:
                            first_audio_ms = elapsed_ms(started)
                            logger.info(
                                "First synthesized PCM after %.0f ms", first_audio_ms
                            )
                            turn_span.set_attribute(
                                VOICE_FIRST_AUDIO_MS, round(first_audio_ms)
                            )
                            first_audio = False
                        if recording is not None:
                            recording.add_audio(pcm)
                        if timeline is not None:
                            timeline.add_audio(pcm)
                        frame = models.BackendAudioFrame(turn, pcm)
                        await self._audio.put(frame)
            completed = True
            if timeline is not None:
                timeline.finish_synthesis()
        finally:
            spoken_text = " ".join(spoken)
            record_spoken(turn_span, spoken_text)
            if completed:
                logger.info('Said: "%s"', spoken_text)
            else:
                logger.info('Interrupted while saying: "%s"', spoken_text)
            if recording is not None:
                heard_text = timeline.heard_text() if timeline is not None else None
                recording.finish(interrupted=not completed, heard_text=heard_text)
        end = models.BackendAudioEnd(turn)
        await self._audio.put(end)


async def _collected(
    phrases: AsyncIterator[str], spoken: list[str]
) -> AsyncGenerator[str]:
    """Pass the phrases on and keep each one that synthesis took in ``spoken``."""
    async for phrase in phrases:
        if phrase.strip():
            spoken.append(phrase.strip())
        yield phrase


def elapsed_ms(started: float) -> float:
    return (asyncio.get_running_loop().time() - started) * 1000
