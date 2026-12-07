import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from typing import Any

from vocalbin import StreamingSpeechToText, events

from cara.audio import AudioFormat

from .ports import (
    FinalTranscript,
    LikelyTranscript,
    RecognitionEvent,
    SpeechDetected,
    SpeechResumed,
    TurnTranscriber,
)

logger = logging.getLogger(__name__)

# How long Cara waits for the turn transcriber before she keeps what the
# streaming recognizer heard.
_TRANSCRIPTION_TIMEOUT_SECONDS = 3.0


class TurnRecognition:
    """Follows the user's turns with a streaming recognizer.

    With a turn transcriber, the streaming recognizer only decides when the
    user has finished. The transcriber then writes the turn down again from its
    audio, which takes longer but understands more. It starts at the likely end
    of the turn while the streaming recognizer listens on, so its text is often
    ready when the turn ends.
    """

    def __init__(
        self,
        streaming_stt: StreamingSpeechToText,
        audio_format: AudioFormat,
        turn_transcriber: TurnTranscriber | None = None,
    ) -> None:
        self._streaming_stt = streaming_stt
        self._audio_format = audio_format
        self._turn_transcriber = turn_transcriber

    async def recognize(
        self, audio: AsyncIterator[bytes], *, previous_reply: str | None = None
    ) -> AsyncGenerator[RecognitionEvent]:
        turn_transcriber = self._turn_transcriber
        if turn_transcriber is None:
            streamed_turn = self._stream(audio)
            async with aclosing(streamed_turn) as stream:
                async for event in stream:
                    yield event
            return
        heard = bytearray()
        kept_audio = _kept(audio, heard)
        streamed_turn = self._stream(kept_audio)
        async with aclosing(streamed_turn) as stream:
            next_event = asyncio.ensure_future(anext(stream))
            # The transcription begun at the likely end of the turn, for the
            # streaming transcript then, and whether it was passed on yet.
            likely: asyncio.Task[str] | None = None
            likely_streamed = ""
            likely_passed_on = False
            try:
                while True:
                    waiting: set[asyncio.Future[Any]] = {next_event}
                    if likely is not None and not likely_passed_on:
                        waiting.add(likely)
                    done, _ = await asyncio.wait(
                        waiting, return_when=asyncio.FIRST_COMPLETED
                    )
                    if likely is not None and likely in done:
                        likely_passed_on = True
                        yield LikelyTranscript(likely.result())
                    if next_event not in done:
                        continue
                    try:
                        event = next_event.result()
                    except StopAsyncIteration:
                        return
                    next_event = asyncio.ensure_future(anext(stream))
                    match event:
                        case LikelyTranscript(text=streamed):
                            await _stop(likely)
                            transcription = self._transcribe(
                                turn_transcriber, bytes(heard), streamed, previous_reply
                            )
                            likely = asyncio.create_task(transcription)
                            likely_streamed = streamed
                            likely_passed_on = False
                        case SpeechResumed():
                            await _stop(likely)
                            likely = None
                            yield event
                        case FinalTranscript(text=streamed) if not streamed:
                            # Noise alone ends a turn without words; a second
                            # look would only invent some.
                            yield event
                            return
                        case FinalTranscript(text=streamed):
                            if likely is not None and streamed == likely_streamed:
                                transcribed = await likely
                            else:
                                transcribed = await self._transcribe(
                                    turn_transcriber,
                                    bytes(heard),
                                    streamed,
                                    previous_reply,
                                )
                            yield FinalTranscript(transcribed)
                            return
                        case _:
                            yield event
            finally:
                await _stop(next_event)
                await _stop(likely)

    async def _stream(
        self, audio: AsyncIterator[bytes]
    ) -> AsyncGenerator[RecognitionEvent]:
        async with self._streaming_stt.listen(audio) as turns:
            async for event in turns:
                match event:
                    case events.TurnEnd(transcript=transcript):
                        yield FinalTranscript(transcript.strip())
                        return
                    case events.TurnEagerEnd(transcript=transcript) if (
                        transcript.strip()
                    ):
                        yield LikelyTranscript(transcript.strip())
                    case events.TurnResume():
                        yield SpeechResumed()
                    case events.TurnStart():
                        yield SpeechDetected()
                    case events.TurnUpdate(transcript=transcript) if transcript.strip():
                        yield SpeechDetected()

    async def _transcribe(
        self,
        turn_transcriber: TurnTranscriber,
        pcm: bytes,
        streamed: str,
        previous_reply: str | None,
    ) -> str:
        """Write the turn down again, or keep ``streamed`` when that fails."""
        try:
            async with asyncio.timeout(_TRANSCRIPTION_TIMEOUT_SECONDS):
                transcribed = await turn_transcriber.transcribe(
                    pcm, self._audio_format, previous_reply=previous_reply
                )
        # Whatever goes wrong, the streaming transcript still answers the turn.
        except Exception:
            logger.warning(
                "Could not transcribe the turn again; keeping the streaming transcript",
                exc_info=True,
            )
            return streamed
        transcribed = transcribed.strip()
        if not transcribed:
            return streamed
        if transcribed != streamed:
            logger.info('Streaming recognition heard: "%s"', streamed)
        return transcribed


async def _stop(task: asyncio.Future[Any] | None) -> None:
    """Cancel ``task`` and wait until it has ended."""
    if task is None:
        return
    task.cancel()
    # Unlike awaiting the task, this never mistakes our own cancellation for its.
    await asyncio.wait((task,))
    if not task.cancelled():
        # The turn is over, so its outcome no longer matters; reading it keeps
        # asyncio from reporting it as never retrieved.
        task.exception()


async def _kept(audio: AsyncIterator[bytes], heard: bytearray) -> AsyncGenerator[bytes]:
    """Pass the audio on and keep a copy of it in ``heard``."""
    async for chunk in audio:
        heard.extend(chunk)
        yield chunk
