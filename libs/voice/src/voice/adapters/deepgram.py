import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AsyncExitStack, aclosing
from uuid import uuid4

from vocalbin.deepgram import StreamingSpeechToText, TextToSpeech, events

from voice import backend
from voice.adapters.hermes import HermesConversation
from voice.audio.models import AudioFormat, AudioFrame
from voice.backend import (
    BackendConnectionOptions,
    TurnRef,
    VoiceBackend,
    VoiceBackendConnector,
)
from voice.config import VoiceSessionConfig

logger = logging.getLogger(__name__)


class DeepgramVoiceConnector(VoiceBackendConnector):
    def __init__(self, settings: VoiceSessionConfig) -> None:
        self._settings = settings

    async def connect(self, options: BackendConnectionOptions) -> VoiceBackend:
        if any(
            fmt.channels != 1 or fmt.sample_width != 2
            for fmt in (options.input_format, options.output_format)
        ):
            raise ValueError("Deepgram requires mono PCM16 input and output")
        resources = AsyncExitStack()
        try:
            conversation = await HermesConversation.connect(
                self._settings.hermes, resources
            )
            speech = self._settings.deepgram
            transcriber = StreamingSpeechToText(
                model=speech.stt_model, sample_rate=options.input_format.sample_rate
            )
            await resources.enter_async_context(transcriber)
            synthesizer = TextToSpeech(
                model=speech.tts_model,
                sample_rate=options.output_format.sample_rate,
                flush_on="chunk",
            )
            await resources.enter_async_context(synthesizer)
            await synthesizer.connect()
            return DeepgramVoiceBackend(
                options,
                transcriber,
                synthesizer,
                conversation,
                resources,
                self._settings.session.speech_start_timeout,
            )
        except BaseException:
            await resources.aclose()
            raise


class DeepgramVoiceBackend(VoiceBackend):
    def __init__(
        self,
        options: BackendConnectionOptions,
        transcriber: StreamingSpeechToText,
        synthesizer: TextToSpeech,
        conversation: HermesConversation,
        resources: AsyncExitStack,
        speech_start_timeout: float,
    ) -> None:
        self._options = options
        self._transcriber = transcriber
        self._synthesizer = synthesizer
        self._conversation = conversation
        self._resources = resources
        self._speech_start_timeout = speech_start_timeout
        self._events: asyncio.Queue[backend.BackendEvent] = asyncio.Queue()
        self._audio: asyncio.Queue[backend.BackendAudio] = asyncio.Queue(maxsize=4)
        self._turn: TurnRef | None = None
        self._input: asyncio.Queue[bytes] | None = None
        self._input_ended = False
        self._turn_task: asyncio.Task[None] | None = None
        self._in_conversation = False
        self._closed = False

    @property
    def input_format(self) -> AudioFormat:
        return self._options.input_format

    @property
    def output_format(self) -> AudioFormat:
        return self._options.output_format

    @property
    def initial_state(self) -> backend.BackendSessionState:
        return backend.BackendSessionState()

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
        if self._turn is not None:
            raise backend.TurnAlreadyActiveError("A voice turn is already active")
        if self._closed:
            raise RuntimeError("The voice session is closed")
        if not self._in_conversation:
            self._in_conversation = True
            self._events.put_nowait(backend.ConversationStarted())
        turn = self._listen()
        return backend.StartedTurn(turn=turn)

    def _listen(self) -> TurnRef:
        turn = TurnRef(uuid4())
        microphone: asyncio.Queue[bytes] = asyncio.Queue(maxsize=16)
        self._turn = turn
        self._input = microphone
        self._input_ended = False
        self._turn_task = asyncio.create_task(self._run_turn(turn, microphone))
        return turn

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

    async def _run_turn(self, turn: TurnRef, microphone: asyncio.Queue[bytes]) -> None:
        try:
            transcript = await self._transcribe(turn, microphone)
            if not transcript:
                self._events.put_nowait(backend.TurnDiscarded(turn))
                self._end_conversation("inactivity")
                return
            self._events.put_nowait(backend.TranscriptCompleted(turn))
            await self._speak(turn, transcript)
            await self._audio.put(backend.BackendAudioEnd(turn))
        except Exception as error:
            logger.exception("Voice turn %s failed", turn.id)
            self._events.put_nowait(backend.TurnFailed(turn, str(error)))
            self._end_conversation("error")
        finally:
            microphone.shutdown(immediate=True)

    async def _transcribe(self, turn: TurnRef, microphone: asyncio.Queue[bytes]) -> str:
        audio = _microphone_frames(microphone)
        stream = self._transcriber.stream(audio)
        heard_speech = False
        async with aclosing(stream):
            try:
                async with asyncio.timeout(self._speech_start_timeout) as deadline:
                    async for event in stream:
                        if isinstance(event, events.TurnEnd):
                            return event.transcript.strip()
                        speech_started = isinstance(event, events.TurnStart) or (
                            isinstance(event, events.TurnUpdate)
                            and bool(event.transcript.strip())
                        )
                        if speech_started and not heard_speech:
                            heard_speech = True
                            deadline.reschedule(None)
                            self._events.put_nowait(backend.TranscriptUpdated(turn))
            except TimeoutError:
                if not deadline.expired():
                    raise
                return ""
        if not self._input_ended or heard_speech:
            raise ConnectionError("Deepgram closed before the final transcript")
        return ""

    async def _speak(self, turn: TurnRef, transcript: str) -> None:
        started = asyncio.get_running_loop().time()
        async with self._conversation.reply(transcript) as phrases:
            first = await anext(phrases, None)
            if first is None:
                return
            self._events.put_nowait(backend.AssistantTextStarted(turn))
            logger.info("First speakable phrase after %.0f ms", _elapsed_ms(started))
            text = _with_first(first, phrases)
            audio = self._synthesizer.stream_incremental(text)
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
            self._end_conversation("interrupted")

    def _end_conversation(self, reason: str) -> None:
        self._turn = None
        self._in_conversation = False
        self._conversation.end_conversation()
        self._events.put_nowait(backend.ConversationEnded(reason))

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
            await self._resources.aclose()


async def _microphone_frames(microphone: asyncio.Queue[bytes]) -> AsyncGenerator[bytes]:
    while True:
        try:
            yield await microphone.get()
        except asyncio.QueueShutDown:
            return


async def _with_first(first: str, rest: AsyncIterator[str]) -> AsyncIterator[str]:
    yield first
    async for phrase in rest:
        yield phrase


def _elapsed_ms(started: float) -> float:
    return (asyncio.get_running_loop().time() - started) * 1000
