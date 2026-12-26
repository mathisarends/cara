import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing

from harnessed.tracing import Span, traced

from cara.speech import SpeechSynthesis, starting_with
from cara.voice import backends as backend
from cara.voice.backends import TurnRef
from cara.voice.recordings import RecordingRole
from cara.voice.tracing import VOICE_FIRST_AUDIO_MS, VOICE_FIRST_TEXT_MS, record_spoken

from .timeline import SpeechTimeline
from .turn_recording import StartRecording

logger = logging.getLogger(__name__)


class SpokenOutput:
    def __init__(
        self,
        synthesizer: SpeechSynthesis,
        streams: backend.BackendStreams,
        start_recording: StartRecording,
    ) -> None:
        self._synthesizer = synthesizer
        self._streams = streams
        self._start_recording = start_recording

    @traced
    async def speak(
        self,
        turn: TurnRef,
        phrases: AsyncIterator[str],
        started: float,
        *,
        turn_span: Span,
        timeline: SpeechTimeline | None = None,
    ) -> None:
        first = await anext(phrases, None)
        if first is not None:
            text_started = backend.AssistantTextStarted(turn)
            self._streams.emit(text_started)
            first_text_ms = elapsed_ms(started)
            logger.info("First speakable phrase after %.0f ms", first_text_ms)
            turn_span.set_attribute(VOICE_FIRST_TEXT_MS, round(first_text_ms))
            text = starting_with(first, phrases)
            await self._speak_text(
                turn, text, started, turn_span=turn_span, timeline=timeline
            )
        end = backend.BackendAudioEnd(turn)
        await self._streams.send_audio(end)

    async def _speak_text(
        self,
        turn: TurnRef,
        phrases: AsyncIterator[str],
        started: float,
        *,
        turn_span: Span,
        timeline: SpeechTimeline | None,
    ) -> None:
        spoken: list[str] = []
        text = _collected(phrases, spoken)
        if timeline is not None:
            text = timeline.spoken(text)
        recording = self._start_recording(
            turn,
            RecordingRole.ASSISTANT,
            self._synthesizer.output_format,
            turn_span=turn_span,
        )
        if recording is not None:
            text = recording.collect_text(text)
        listeners = [
            listener.add_audio
            for listener in (recording, timeline)
            if listener is not None
        ]
        audio = self._synthesizer.synthesize(text)
        completed = False
        try:
            async with aclosing(audio), aclosing(_voiced(audio)) as voiced:
                first_audio = True
                async for pcm in voiced:
                    if first_audio:
                        _note_first_audio(turn_span, started)
                        first_audio = False
                    for add_audio in listeners:
                        add_audio(pcm)
                    frame = backend.BackendAudioFrame(turn, pcm)
                    await self._streams.send_audio(frame)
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


def _note_first_audio(turn_span: Span, started: float) -> None:
    first_audio_ms = elapsed_ms(started)
    logger.info("First synthesized PCM after %.0f ms", first_audio_ms)
    turn_span.set_attribute(VOICE_FIRST_AUDIO_MS, round(first_audio_ms))


async def _voiced(audio: AsyncIterator[bytes]) -> AsyncGenerator[bytes]:
    async for pcm in audio:
        if pcm:
            yield pcm


async def _collected(
    phrases: AsyncIterator[str], spoken: list[str]
) -> AsyncGenerator[str]:
    async for phrase in phrases:
        if phrase.strip():
            spoken.append(phrase.strip())
        yield phrase


def elapsed_ms(started: float) -> float:
    return (asyncio.get_running_loop().time() - started) * 1000
