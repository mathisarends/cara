import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, asynccontextmanager
from uuid import uuid4

from harnessed import events as agent_events
from harnessed.events.stream import StreamItem
from harnessed.models import UserMessage

from cara.agent import Conversation
from cara.audio.models import AudioFormat, AudioFrame
from cara.situation.rooms import VOICE_ORIGIN, VoiceOrigin
from cara.speech.ports import (
    FinalTranscript,
    SpeakerMatch,
    SpeakerRecognizer,
    SpeechDetected,
    SpeechRecognition,
    SpeechSynthesis,
)
from cara.voice import spoken as backend
from cara.voice.acknowledgement import Acknowledge, acknowledged_phrases
from cara.voice.spoken import (
    TurnRef,
    VoiceBackend,
)
from cara.voice.spoken.phrases import speakable_phrases

logger = logging.getLogger(__name__)


class SpokenTurns(VoiceBackend):
    def __init__(
        self,
        input_format: AudioFormat,
        transcriber: SpeechRecognition,
        synthesizer: SpeechSynthesis,
        conversation: Conversation,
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
        self._conversation = conversation
        self._speech_start_timeout_seconds = speech_start_timeout_seconds
        self._events: asyncio.Queue[backend.BackendEvent] = asyncio.Queue()
        self._audio: asyncio.Queue[backend.BackendAudio] = asyncio.Queue(maxsize=4)
        self._turn: TurnRef | None = None
        self._input: asyncio.Queue[bytes] | None = None
        self._input_ended = False
        self._turn_task: asyncio.Task[None] | None = None
        self._in_conversation = False
        self._room_id: str | None = None
        self._follow_up = True
        self._closed = False

    @property
    def input_format(self) -> AudioFormat:
        return self._input_format

    @property
    def output_format(self) -> AudioFormat:
        return self._synthesizer.output_format

    async def events(self) -> AsyncIterator[backend.BackendEvent]:
        while True:
            event = await self._events.get()
            yield event
            if isinstance(event, backend.SessionClosed):
                return

    async def output_audio(self) -> AsyncIterator[backend.BackendAudio]:
        while True:
            try:
                yield await self._audio.get()
            except asyncio.QueueShutDown:
                return

    async def start_turn(self, request: backend.StartTurn) -> backend.StartedTurn:
        self._enter_turn()
        self._room_id = request.room_id
        self._follow_up = True
        turn = self._listen()
        return backend.StartedTurn(turn=turn)

    async def start_assistant_turn(
        self,
        prompt: str,
        *,
        room_id: str | None = None,
        follow_up: bool = True,
        verbatim: bool = False,
    ) -> backend.StartedTurn:
        self._enter_turn()
        self._room_id = room_id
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
        return backend.StartedTurn(turn=turn)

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
            raise backend.TurnAlreadyActiveError("A voice turn is already active")
        if self._closed:
            raise RuntimeError("The voice session is closed")
        if not self._in_conversation:
            self._in_conversation = True
            self._events.put_nowait(backend.ConversationStarted())

    def _listen(self) -> TurnRef:
        turn = TurnRef(uuid4())
        microphone: asyncio.Queue[bytes] = asyncio.Queue(maxsize=16)
        self._turn = turn
        self._input = microphone
        self._input_ended = False
        self._turn_task = asyncio.create_task(self._run_turn(turn, microphone))
        return turn

    async def _run_turn(self, turn: TurnRef, microphone: asyncio.Queue[bytes]) -> None:
        acknowledgement = None
        try:
            sample = bytearray() if self._speaker_recognizer is not None else None
            transcript = await self._transcribe(turn, microphone, sample)
            if not transcript:
                self._events.put_nowait(backend.TurnDiscarded(turn))
                await self._end_conversation("inactivity")
                return
            if self._acknowledge is not None:
                acknowledgement = asyncio.create_task(self._acknowledge(transcript))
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
            self._events.put_nowait(backend.TranscriptCompleted(turn, speaker))
            origin = None
            if self._room_id is not None:
                name = speaker.name if speaker is not None else None
                origin = VoiceOrigin(self._room_id, name)
            token = VOICE_ORIGIN.set(origin)
            try:
                await self._answer(turn, transcript, acknowledgement)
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
            if verbatim:
                started = asyncio.get_running_loop().time()
                async with aclosing(_announcement_text(prompt)) as phrases:
                    await self._synthesize(turn, phrases, started)
                audio_end = backend.BackendAudioEnd(turn)
                await self._audio.put(audio_end)
            else:
                await self._answer(turn, prompt)
        except Exception as error:
            logger.exception("Voice turn %s failed", turn.id)
            await self._fail(turn, error)

    async def _fail(self, turn: TurnRef, error: Exception) -> None:
        self._events.put_nowait(backend.TurnFailed(turn, str(error)))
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
                            self._events.put_nowait(backend.TranscriptUpdated(turn))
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
        prompt: str,
        acknowledgement: asyncio.Task[str | None] | None = None,
    ) -> None:
        started = asyncio.get_running_loop().time()
        answer = self._answer_phrases(turn, prompt)
        spoken = (
            answer
            if acknowledgement is None
            else acknowledged_phrases(answer, acknowledgement)
        )
        async with spoken as phrases:
            await self._synthesize(turn, phrases, started)
        audio_end = backend.BackendAudioEnd(turn)
        await self._audio.put(audio_end)

    @asynccontextmanager
    async def _answer_phrases(
        self, turn: TurnRef, prompt: str
    ) -> AsyncGenerator[AsyncIterator[str]]:
        async with self._conversation.stream(prompt) as stream:
            deltas = self._text_deltas(turn, stream)
            async with aclosing(deltas), aclosing(speakable_phrases(deltas)) as phrases:
                yield phrases

    async def _text_deltas(
        self, turn: TurnRef, stream: AsyncIterator[StreamItem[None]]
    ) -> AsyncGenerator[str]:
        async for event in stream:
            match event:
                case agent_events.TextDeltaEvent(text=text):
                    yield text
                case agent_events.ToolCallRequestedEvent(call=call):
                    self._events.put_nowait(
                        backend.AssistantToolStarted(turn, call.name)
                    )
                case agent_events.ToolCallFinishedEvent(call=call):
                    self._events.put_nowait(
                        backend.AssistantToolCompleted(turn, call.name)
                    )

    async def _synthesize(
        self, turn: TurnRef, phrases: AsyncIterator[str], started: float
    ) -> None:
        first = await anext(phrases, None)
        if first is None:
            return
        self._events.put_nowait(backend.AssistantTextStarted(turn))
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
                    frame = backend.BackendAudioFrame(turn, pcm)
                    await self._audio.put(frame)

    async def playback_completed(self, turn: TurnRef) -> None:
        if self._turn != turn:
            return
        self._events.put_nowait(backend.TurnCompleted(turn))
        if not self._follow_up:
            await self._end_conversation("completed")
            return
        follow_up = self._listen()
        self._events.put_nowait(backend.TurnStarted(follow_up))

    async def interrupt(self, turn: TurnRef, sequence: int | None) -> None:
        if self._turn != turn:
            return
        task = self._turn_task
        self._turn = None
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
            await self._conversation.append_context(notice)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._turn is not None:
                await self.interrupt(self._turn, None)
        finally:
            self._audio.shutdown(immediate=True)
            self._events.put_nowait(backend.SessionClosed("closed"))

    async def _end_conversation(self, reason: str) -> None:
        await self._conversation.close()
        self._turn = None
        self._in_conversation = False
        self._events.put_nowait(backend.ConversationEnded(reason))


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


async def _with_first(first: str, rest: AsyncIterator[str]) -> AsyncIterator[str]:
    yield first
    async for phrase in rest:
        yield phrase


def _elapsed_ms(started: float) -> float:
    return (asyncio.get_running_loop().time() - started) * 1000
