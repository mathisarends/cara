import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
from uuid import uuid4

from harnessed import events as agent_events
from harnessed.events.stream import StreamItem
from harnessed.models import UserMessage

from cara.agent import LiveThread
from cara.audio import AudioFormat, AudioFrame
from cara.situation import VOICE_ORIGIN, VoiceOrigin
from cara.speech import (
    FinalTranscript,
    SpeakerMatch,
    SpeakerRecognizer,
    SpeechDetected,
    SpeechRecognition,
    SpeechSynthesis,
)
from cara.voice.acknowledgement import Acknowledge, acknowledged_phrases
from cara.voice.activation import ActivationKind

from . import models
from .errors import TurnAlreadyActiveError
from .models import TurnRef
from .phrases import speakable_phrases
from .port import VoiceBackend

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _RequestOrigin:
    room_id: str | None
    speaker: str | None


class SpokenTurns(VoiceBackend):
    def __init__(
        self,
        input_format: AudioFormat,
        transcriber: SpeechRecognition,
        synthesizer: SpeechSynthesis,
        live_thread: LiveThread,
        speech_start_timeout_seconds: float,
        *,
        speaker_recognizer: SpeakerRecognizer | None = None,
        acknowledge: Acknowledge | None = None,
    ) -> None:
        if speaker_recognizer is not None and input_format != AudioFormat():
            raise ValueError("Speaker recognition requires 16 kHz mono PCM16")
        self._speaker_recognizer = speaker_recognizer
        self._acknowledge = acknowledge
        self._input_format = input_format
        self._transcriber = transcriber
        self._synthesizer = synthesizer
        self._live_thread = live_thread
        self._speech_start_timeout_seconds = speech_start_timeout_seconds
        self._events: asyncio.Queue[models.BackendEvent] = asyncio.Queue()
        self._audio: asyncio.Queue[models.BackendAudio] = asyncio.Queue(maxsize=4)
        self._turn: TurnRef | None = None
        self._input: asyncio.Queue[bytes] | None = None
        self._input_ended = False
        self._turn_task: asyncio.Task[None] | None = None
        self._in_conversation = False
        self._room_id: str | None = None
        self._last_request_origin: _RequestOrigin | None = None
        self._follow_up = True
        self._closed = False

    @property
    def input_format(self) -> AudioFormat:
        return self._input_format

    @property
    def output_format(self) -> AudioFormat:
        return self._synthesizer.output_format

    async def events(self) -> AsyncIterator[models.BackendEvent]:
        while True:
            event = await self._events.get()
            yield event
            if isinstance(event, models.SessionClosed):
                return

    async def output_audio(self) -> AsyncIterator[models.BackendAudio]:
        while True:
            try:
                yield await self._audio.get()
            except asyncio.QueueShutDown:
                return

    async def start_turn(self, request: models.StartTurn) -> models.StartedTurn:
        self._enter_turn()
        self._room_id = request.room_id
        self._follow_up = True
        turn = self._listen(barge_in=request.activation is ActivationKind.BARGE_IN)
        return models.StartedTurn(turn=turn)

    async def start_assistant_turn(
        self,
        prompt: str,
        *,
        room_id: str | None = None,
        follow_up: bool = True,
        verbatim: bool = False,
    ) -> models.StartedTurn:
        self._enter_turn()
        self._synthesizer.warm_up()
        self._room_id = room_id
        self._last_request_origin = None
        self._follow_up = follow_up
        turn = TurnRef(uuid4())
        self._turn = turn
        self._input = None
        origin = VoiceOrigin(room_id) if room_id is not None else None
        token = VOICE_ORIGIN.set(origin)
        try:
            self._turn_task = asyncio.create_task(self._respond(turn, prompt, verbatim))
        finally:
            VOICE_ORIGIN.reset(token)
        return models.StartedTurn(turn=turn)

    async def send_input(self, turn: TurnRef, frame: AudioFrame) -> None:
        microphone = self._input
        if self._turn == turn and microphone is not None:
            try:
                await microphone.put(frame.pcm)
            except asyncio.QueueShutDown:
                pass  # The recognizer finished while the uploader was waiting.

    async def end_input(self, turn: TurnRef, next_sequence: int) -> None:
        if self._turn == turn and self._input is not None:
            self._input_ended = True
            self._input.shutdown()

    def _enter_turn(self) -> None:
        if self._turn is not None:
            raise TurnAlreadyActiveError("A voice turn is already active")
        if self._closed:
            raise RuntimeError("The voice session is closed")
        if not self._in_conversation:
            self._in_conversation = True
            self._events.put_nowait(models.ConversationStarted())

    def _listen(self, *, barge_in: bool = False) -> TurnRef:
        # The user is still speaking, so the speech connection can reopen unnoticed.
        self._synthesizer.warm_up()
        turn = TurnRef(uuid4())
        microphone: asyncio.Queue[bytes] = asyncio.Queue(maxsize=16)
        self._turn = turn
        self._input = microphone
        self._input_ended = False
        self._turn_task = asyncio.create_task(
            self._run_turn(turn, microphone, barge_in)
        )
        return turn

    async def _run_turn(
        self, turn: TurnRef, microphone: asyncio.Queue[bytes], barge_in: bool
    ) -> None:
        acknowledgement = None
        try:
            sample = bytearray() if self._speaker_recognizer is not None else None
            transcript = await self._transcribe(turn, microphone, sample)
            if not transcript.strip():
                self._events.put_nowait(models.TurnDiscarded(turn))
                await self._end_conversation("inactivity")
                return
            speaker = None
            if self._speaker_recognizer is not None and sample is not None:
                try:
                    speaker = await asyncio.to_thread(
                        self._speaker_recognizer.identify, bytes(sample)
                    )
                except Exception:
                    logger.exception(
                        "Could not identify the speaker for turn %s", turn.id
                    )
                    speaker = SpeakerMatch()
            self._events.put_nowait(models.TranscriptCompleted(turn, speaker))
            name = speaker.name if speaker is not None else None
            request_origin = _RequestOrigin(self._room_id, name)
            steering = barge_in and self._last_request_origin == request_origin
            self._last_request_origin = request_origin
            if self._acknowledge is not None:
                acknowledgement = asyncio.create_task(
                    self._acknowledge(transcript, steering=steering)
                )
            origin = None
            if self._room_id is not None:
                origin = VoiceOrigin(self._room_id, name)
            token = VOICE_ORIGIN.set(origin)
            try:
                started = asyncio.get_running_loop().time()
                if steering:
                    answer = await self._live_thread.resume(transcript)
                else:
                    await self._live_thread.stop()
                    answer = await self._live_thread.start(transcript)
                await self._answer(turn, answer, started, acknowledgement)
            finally:
                VOICE_ORIGIN.reset(token)
        except Exception as error:
            logger.exception("Voice turn %s failed", turn.id)
            await self._fail(turn, error)
        finally:
            microphone.shutdown(immediate=True)
            if acknowledgement is not None:
                acknowledgement.cancel()
                await asyncio.gather(acknowledgement, return_exceptions=True)

    async def _respond(self, turn: TurnRef, prompt: str, verbatim: bool) -> None:
        try:
            started = asyncio.get_running_loop().time()
            if verbatim:
                async with aclosing(_announcement_text(prompt)) as phrases:
                    await self._synthesize(turn, phrases, started)
                audio_end = models.BackendAudioEnd(turn)
                await self._audio.put(audio_end)
            else:
                await self._live_thread.stop()
                answer = await self._live_thread.start(prompt)
                await self._answer(turn, answer, started)
        except Exception as error:
            logger.exception("Voice turn %s failed", turn.id)
            await self._fail(turn, error)

    async def _fail(self, turn: TurnRef, error: Exception) -> None:
        self._events.put_nowait(models.TurnFailed(turn, str(error)))
        await self._end_conversation("error")

    async def _transcribe(
        self, turn: TurnRef, microphone: asyncio.Queue[bytes], sample: bytearray | None
    ) -> str:
        audio = _microphone_frames(microphone, sample)
        stream = self._transcriber.recognize(audio)
        heard_speech = False
        async with aclosing(audio), aclosing(stream):
            try:
                async with asyncio.timeout(
                    self._speech_start_timeout_seconds
                ) as deadline:
                    async for event in stream:
                        if isinstance(event, FinalTranscript):
                            return event.text
                        if isinstance(event, SpeechDetected) and not heard_speech:
                            heard_speech = True
                            deadline.reschedule(None)
                            self._events.put_nowait(models.TranscriptUpdated(turn))
            except TimeoutError:
                if not deadline.expired():
                    raise
                return ""
        if not self._input_ended or heard_speech:
            raise ConnectionError(
                "Speech recognition closed before the final transcript"
            )
        return ""

    async def _answer(
        self,
        turn: TurnRef,
        answer: AsyncGenerator[StreamItem[None]],
        started: float,
        acknowledgement: asyncio.Task[str | None] | None = None,
    ) -> None:
        async with aclosing(answer) as stream:
            deltas = self._text_deltas(turn, stream)
            async with aclosing(deltas), aclosing(speakable_phrases(deltas)) as spoken:
                if acknowledgement is None:
                    await self._synthesize(turn, spoken, started)
                else:
                    async with acknowledged_phrases(spoken, acknowledgement) as phrases:
                        await self._synthesize(turn, phrases, started)
        audio_end = models.BackendAudioEnd(turn)
        await self._audio.put(audio_end)

    async def _text_deltas(
        self, turn: TurnRef, stream: AsyncIterator[StreamItem[None]]
    ) -> AsyncGenerator[str]:
        async for event in stream:
            match event:
                case agent_events.TextDeltaEvent(text=text):
                    yield text
                case agent_events.ToolCallRequestedEvent(call=call):
                    self._events.put_nowait(
                        models.AssistantToolStarted(turn, call.name)
                    )
                case agent_events.ToolCallFinishedEvent(call=call):
                    self._events.put_nowait(
                        models.AssistantToolCompleted(turn, call.name)
                    )

    async def _synthesize(
        self, turn: TurnRef, phrases: AsyncIterator[str], started: float
    ) -> None:
        first = await anext(phrases, None)
        if first is None:
            return
        self._events.put_nowait(models.AssistantTextStarted(turn))
        logger.info("First speakable phrase after %.0f ms", _elapsed_ms(started))
        text = _with_first(first, phrases)
        audio = self._synthesizer.synthesize(text)
        first_audio = True
        async with aclosing(audio):
            async for pcm in audio:
                if pcm:
                    if first_audio:
                        logger.info(
                            "First synthesized PCM after %.0f ms",
                            _elapsed_ms(started),
                        )
                        first_audio = False
                    frame = models.BackendAudioFrame(turn, pcm)
                    await self._audio.put(frame)

    async def playback_completed(self, turn: TurnRef) -> None:
        if self._turn != turn:
            return
        self._events.put_nowait(models.TurnCompleted(turn))
        if not self._follow_up:
            await self._end_conversation("completed")
            return
        follow_up = self._listen()
        self._events.put_nowait(models.TurnStarted(follow_up))

    async def interrupt(self, turn: TurnRef, sequence: int | None) -> None:
        if self._turn != turn:
            return
        task = self._turn_task
        self._turn = None
        if sequence is not None:
            self._live_thread.pause()
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self._input is not None:
            self._input.shutdown(immediate=True)
        if sequence is None:
            await self._end_conversation("interrupted")
        else:
            notice = UserMessage(
                "The user interrupted this voice turn. Playback may be incomplete."
            )
            await self._live_thread.append_context(notice)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._turn is not None:
                await self.interrupt(self._turn, None)
            elif self._in_conversation:
                await self._end_conversation("closed")
        finally:
            self._audio.shutdown(immediate=True)
            self._events.put_nowait(models.SessionClosed("closed"))

    async def _end_conversation(self, reason: str) -> None:
        await self._live_thread.close()
        self._turn = None
        self._in_conversation = False
        self._last_request_origin = None
        self._events.put_nowait(models.ConversationEnded(reason))


async def _microphone_frames(
    microphone: asyncio.Queue[bytes], sample: bytearray | None
) -> AsyncGenerator[bytes]:
    while True:
        try:
            frame = await microphone.get()
        except asyncio.QueueShutDown:
            return
        if sample is not None:
            sample.extend(frame)
            # Keep recent audio so a long wake/follow-up pause cannot fill the sample.
            del sample[: -12 * 16_000 * 2]
        yield frame


async def _announcement_text(message: str) -> AsyncGenerator[str]:
    yield message


async def _with_first(first: str, rest: AsyncIterator[str]) -> AsyncGenerator[str]:
    yield first
    async for phrase in rest:
        yield phrase


def _elapsed_ms(started: float) -> float:
    return (asyncio.get_running_loop().time() - started) * 1000
