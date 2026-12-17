"""In-memory test doubles for agent plugins and voice ports."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterable
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
from types import TracebackType
from typing import Self
from uuid import uuid4

from harnessed import Agent, Plugin, Service, hook, needs, tool
from harnessed.events import TextDeltaEvent
from harnessed.models import InputOrigin, Message, Model, ModelRequest, UserMessage

from cara.agent import AgentStarted, Conversations, LiveThread, ProactivePrompts
from cara.audio import (
    AudioFormat,
    AudioFrame,
    AudioInput,
    AudioOutputSettings,
    Devices,
    Speaker,
)
from cara.speech import FinalTranscript, SpeechDetected
from cara.threads import ThreadSettings, ThreadStore
from cara.voice import VoiceRecording
from cara.voice.activation import Activation, ActivationSource
from cara.voice.hooks import BargeInSignal
from cara.voice.lifecycle import VoiceLifecycleEvent, VoiceLifecycleObserver
from cara.voice.spoken import (
    BackendAudio,
    BackendEvent,
    Interruption,
    StartedTurn,
    StartTurn,
    TurnAlreadyActiveError,
    TurnRef,
    VoiceBackend,
)

CHUNK = b"\x00\x00" * 1_280


async def settle() -> None:
    for _ in range(50):
        await asyncio.sleep(0)


def is_conversation_notice(message: Message) -> bool:
    """Whether the live thread wrote ``message`` to say that a conversation began."""
    return message.text.startswith("A new conversation began")


def user_texts(request: ModelRequest) -> list[str]:
    """The user messages of ``request``, without the note that a conversation began."""
    return [
        message.text
        for message in request.messages
        if isinstance(message, UserMessage) and not is_conversation_notice(message)
    ]


@dataclass(frozen=True, slots=True)
class EndInput:
    turn: TurnRef
    next_sequence: int


@dataclass(frozen=True, slots=True)
class Interrupt:
    turn: TurnRef
    sequence: int | None


@dataclass(frozen=True, slots=True)
class PlaybackCompleted:
    turn: TurnRef


class FakeVoiceBackend(VoiceBackend):
    def __init__(self) -> None:
        self._events: asyncio.Queue[BackendEvent | Exception | None] = asyncio.Queue()
        self._audio: asyncio.Queue[BackendAudio | Exception | None] = asyncio.Queue()
        self.start_requests: list[StartTurn] = []
        self.started_turns: list[TurnRef] = []
        self.inputs: list[tuple[TurnRef, int]] = []
        self.commands: list[EndInput | Interrupt | PlaybackCompleted] = []
        self.input_error: Exception | None = None
        self.assistant_prompts: list[str] = []
        # While true the backend refuses assistant turns, as when it still
        # listens for a follow-up.
        self.busy = False
        self.close_calls = 0

    @property
    def input_format(self) -> AudioFormat:
        return AudioFormat(sample_rate=16_000)

    @property
    def output_format(self) -> AudioFormat:
        return AudioFormat(sample_rate=24_000)

    def emit(self, event: BackendEvent | Exception | None) -> None:
        """Deliver an event; an exception fails the stream, ``None`` ends it."""
        self._events.put_nowait(event)

    def emit_audio(self, audio: BackendAudio | Exception | None) -> None:
        self._audio.put_nowait(audio)

    async def events(self) -> AsyncIterator[BackendEvent]:
        while (event := await self._events.get()) is not None:
            if isinstance(event, Exception):
                raise event
            yield event

    async def output_audio(self) -> AsyncIterator[BackendAudio]:
        while (audio := await self._audio.get()) is not None:
            if isinstance(audio, Exception):
                raise audio
            yield audio

    async def start_turn(self, request: StartTurn) -> StartedTurn:
        turn = TurnRef(uuid4())
        self.start_requests.append(request)
        self.started_turns.append(turn)
        return StartedTurn(turn=turn)

    async def start_assistant_turn(
        self,
        prompt: str,
        *,
        room_id: str | None = None,
        follow_up: bool = True,
        verbatim: bool = False,
    ) -> StartedTurn:
        if self.busy:
            raise TurnAlreadyActiveError("A voice turn is already active")
        turn = TurnRef(uuid4())
        self.assistant_prompts.append(prompt)
        self.started_turns.append(turn)
        return StartedTurn(turn=turn)

    async def send_input(self, turn: TurnRef, frame: AudioFrame) -> None:
        if self.input_error is not None:
            raise self.input_error
        self.inputs.append((turn, frame.sequence))

    async def end_input(self, turn: TurnRef, next_sequence: int) -> None:
        self.commands.append(EndInput(turn, next_sequence))

    async def interrupt(self, turn: TurnRef, interruption: Interruption | None) -> None:
        sequence = interruption.sequence if interruption is not None else None
        self.commands.append(Interrupt(turn, sequence))

    async def playback_completed(self, turn: TurnRef) -> None:
        self.commands.append(PlaybackCompleted(turn))

    async def close(self) -> None:
        self.close_calls += 1


class StreamingAudioInput(AudioInput):
    """A microphone whose chunks, failure and end the test controls."""

    def __init__(self) -> None:
        self._active = False
        self._chunks: asyncio.Queue[bytes | Exception | None] = asyncio.Queue()
        self.stop_calls = 0

    @property
    def sample_rate(self) -> int:
        return 16_000

    @property
    def channels(self) -> int:
        return 1

    @property
    def frames_per_chunk(self) -> int:
        return 1_280

    @property
    def is_active(self) -> bool:
        return self._active

    async def start(self) -> None:
        self._active = True

    async def stop(self) -> None:
        self.stop_calls += 1
        self._active = False
        self._chunks.put_nowait(None)

    def emit(self, chunk: bytes | Exception | None = CHUNK) -> None:
        self._chunks.put_nowait(chunk)

    async def stream_chunks(self) -> AsyncIterator[bytes]:
        while self._active and (chunk := await self._chunks.get()) is not None:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk


class RecordingAudioOutput(Speaker):
    """A speaker that records what it is asked to play and how it is connected."""

    def __init__(self, name: str = "local") -> None:
        self._settings = AudioOutputSettings(name=name)
        self.chunks: list[bytes] = []
        self.start_formats: list[tuple[int, int]] = []
        self.finish_calls = 0
        self.clear_calls = 0
        self.stop_calls = 0
        self.connect_calls = 0
        self.disconnect_calls = 0
        # Set to make connecting fail, as for a speaker that is unreachable.
        self.connect_error: Exception | None = None
        self.ducked = False

    async def __aenter__(self) -> Self:
        if self.connect_error is not None:
            raise self.connect_error
        self.connect_calls += 1
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self.disconnect_calls += 1

    @property
    def settings(self) -> AudioOutputSettings:
        return self._settings

    @asynccontextmanager
    async def duck_while_listening(self) -> AsyncGenerator[None]:
        self.ducked = True
        try:
            yield
        finally:
            self.ducked = False

    @property
    def is_playing(self) -> bool:
        return False

    async def start(self, *, sample_rate: int, channels: int) -> None:
        self.start_formats.append((sample_rate, channels))

    async def stop(self) -> None:
        self.stop_calls += 1

    async def play_chunk(self, chunk: bytes) -> None:
        self.chunks.append(chunk)

    async def finish_response(self) -> None:
        self.finish_calls += 1

    async def clear_buffer(self) -> None:
        self.clear_calls += 1


class FakeAudioDevices:
    """One microphone and one speaker that the test controls and inspects."""

    def __init__(self) -> None:
        self.input = StreamingAudioInput()
        self.output = RecordingAudioOutput()

    def plugin(self) -> Devices:
        return Devices({"local": self.input}, self.output)


class ManualActivationSource(ActivationSource):
    def __init__(self) -> None:
        self._activations: asyncio.Queue[Activation | None] = asyncio.Queue()

    def activate(self, activation: Activation) -> None:
        self._activations.put_nowait(activation)

    def end(self) -> None:
        self._activations.put_nowait(None)

    async def activations(self) -> AsyncIterator[Activation]:
        while (activation := await self._activations.get()) is not None:
            yield activation


class ManualBargeIn:
    def __init__(self) -> None:
        self._signals: asyncio.Queue[BargeInSignal] = asyncio.Queue()

    def signal(self, sequence: int) -> None:
        self._signals.put_nowait(BargeInSignal(sequence=sequence))

    async def signals(self) -> AsyncIterator[BargeInSignal]:
        while True:
            yield await self._signals.get()


class RecordingObserver(VoiceLifecycleObserver):
    def __init__(self) -> None:
        self.events: list[VoiceLifecycleEvent] = []

    async def on_lifecycle_event(self, event: VoiceLifecycleEvent) -> None:
        self.events.append(event)

    @property
    def names(self) -> list[str]:
        return [type(event).__name__ for event in self.events]


class ScriptedPrompts(Plugin):
    """Send prompts, then run ``proactive`` turns the assistant starts itself."""

    _live_thread = needs(LiveThread)
    _proactive_prompts = needs(ProactivePrompts)

    def __init__(
        self,
        *prompts: str,
        on_reply: Callable[[str], None] | None = None,
        proactive: int = 0,
    ) -> None:
        super().__init__()
        self._prompts = prompts
        self._on_reply = on_reply
        self._proactive = proactive

    @hook(AgentStarted)
    async def _send_prompts(self, event: AgentStarted) -> None:
        for prompt in self._prompts:
            await self._send(prompt, InputOrigin.USER)
        if self._proactive:
            async with asyncio.timeout(10):
                proactive_prompts = aiter(self._proactive_prompts.prompts())
                for _ in range(self._proactive):
                    scheduled = await anext(proactive_prompts)
                    await self._send(scheduled.prompt, InputOrigin.APPLICATION)

    async def _send(self, prompt: str, origin: InputOrigin) -> None:
        deltas: list[str] = []
        answer = await self._live_thread.start(prompt, origin=origin)
        async with aclosing(answer) as stream:
            deltas.extend(
                [
                    update.text
                    async for update in stream
                    if isinstance(update, TextDeltaEvent)
                ]
            )
        if self._on_reply is not None:
            self._on_reply("".join(deltas))


class Calculator(Plugin):
    @tool(description="Add two integers.", readonly=True)
    def add(self, left: int, right: int) -> int:
        return left + right


class TextTranscriber:
    """Recognizes each audio frame as the text it is encoded from.

    ``previous_replies`` keeps what Cara had said before each turn.
    """

    def __init__(self) -> None:
        self.previous_replies: list[str | None] = []

    async def recognize(
        self,
        audio: AsyncIterator[bytes],
        *,
        previous_reply: str | None = None,
        keyterms: tuple[str, ...] = (),
    ) -> AsyncGenerator[SpeechDetected | FinalTranscript]:
        self.previous_replies.append(previous_reply)
        async for frame in audio:
            yield SpeechDetected()
            yield FinalTranscript(frame.decode())


class TextSynthesizer:
    """Synthesizes each phrase as its encoded text."""

    output_format = AudioFormat()

    def warm_up(self) -> None:
        pass

    async def synthesize(self, phrases: AsyncIterator[str]) -> AsyncGenerator[bytes]:
        async for phrase in phrases:
            yield phrase.encode()


class MemoryRecorder:
    """Keeps recordings in memory, at a location named after turn and role."""

    def __init__(self) -> None:
        self.recordings: list[VoiceRecording] = []

    def record(self, recording: VoiceRecording) -> str:
        self.recordings.append(recording)
        return f"memory://{recording.turn_id}/{recording.role}.wav"


def cara_host(
    model: Model | str,
    *,
    plugins: Iterable[Plugin] = (),
    host_plugins: Iterable[Plugin] = (),
    thread_store: ThreadStore | None = None,
    thread_settings: ThreadSettings | None = None,
) -> list[Plugin]:
    """A host whose conversation runs ``plugins`` beside ``host_plugins``."""
    proactive_prompts = ProactivePrompts()
    session_plugins: list[Plugin] = [
        Service(ProactivePrompts, proactive_prompts),
        *plugins,
    ]
    if thread_store is not None:
        thread_service = Service(ThreadStore, thread_store)
        session_plugins.append(thread_service)
    conversation_agent = Agent(model=model, plugins=session_plugins)
    conversations = Conversations(
        conversation_agent,
        proactive_prompts,
        thread_store=thread_store,
        thread_settings=thread_settings,
    )
    return [conversations, *host_plugins]
