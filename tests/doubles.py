import asyncio
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Callable,
    Coroutine,
    Iterable,
)
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Self
from uuid import uuid4

from harnessed import Agent, Plugin, Service, Session, hook, needs, tool
from harnessed.models import InputOrigin, Message, Model, ModelRequest, UserMessage

from cara.agent import AgentStarted, Conversation, ConversationHost, ProactivePrompts
from cara.audio import (
    AudioFormat,
    AudioFrame,
    AudioInput,
    AudioOutputSettings,
    Devices,
    Ducking,
    Speaker,
)
from cara.conversations import ConversationSettings, ConversationStore
from cara.voice import Activation, ActivationSource, BargeInSignal
from cara.voice.backend import (
    BackendAudio,
    BackendEvent,
    Interruption,
    StartedTurn,
    StartTurn,
    TurnAlreadyActiveError,
    TurnRef,
    VoiceBackend,
)
from cara.voice.lifecycle import VoiceLifecycleEvent, VoiceLifecycleObserver

CHUNK = b"\x00\x00" * 1_280


async def settle() -> None:
    for _ in range(50):
        await asyncio.sleep(0)


@asynccontextmanager
async def in_background(service: Coroutine[Any, Any, None]) -> AsyncGenerator[None]:
    running = asyncio.create_task(service)
    try:
        yield
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)


def is_conversation_notice(message: Message) -> bool:
    return message.text.startswith("A new conversation began")


def user_texts(request: ModelRequest) -> list[str]:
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
    follow_up_room: str | None = None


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
        self.listens_for_follow_up = False
        self.close_calls = 0

    @property
    def input_format(self) -> AudioFormat:
        return AudioFormat(sample_rate=16_000)

    @property
    def output_format(self) -> AudioFormat:
        return AudioFormat(sample_rate=24_000)

    def emit(self, event: BackendEvent | Exception | None) -> None:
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
        if self.listens_for_follow_up:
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

    async def playback_completed(
        self, turn: TurnRef, *, follow_up_room: str | None = None
    ) -> None:
        self.commands.append(PlaybackCompleted(turn, follow_up_room))

    async def close(self) -> None:
        self.close_calls += 1


class StreamingAudioInput(AudioInput):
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
    def __init__(self, name: str = "local") -> None:
        self._settings = AudioOutputSettings(name=name)
        self.chunks: list[bytes] = []
        self.start_formats: list[tuple[int, int]] = []
        self.finish_calls = 0
        self.clear_calls = 0
        self.stop_calls = 0
        self.connect_calls = 0
        self.disconnect_calls = 0
        self.connect_error: Exception | None = None
        self.levels: list[Ducking] = []
        self.music = False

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

    @property
    def ducked(self) -> bool:
        return bool(self.levels) and self.levels[-1] is Ducking.SPEECH

    async def set_ducking(self, level: Ducking) -> None:
        self.levels.append(level)

    async def music_playing(self) -> bool:
        return self.music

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
    _conversation = needs(Conversation)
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
        async with AsyncExitStack() as sessions:
            session = await sessions.enter_async_context(self._conversation.session())
            for prompt in self._prompts:
                if self._conversation.context_reset:
                    await sessions.aclose()
                    session = await sessions.enter_async_context(
                        self._conversation.session()
                    )
                await self._send(session, prompt, InputOrigin.USER)
            if self._proactive:
                async with asyncio.timeout(10):
                    proactive_prompts = aiter(self._proactive_prompts.prompts())
                    for _ in range(self._proactive):
                        scheduled = await anext(proactive_prompts)
                        await self._send(
                            session, scheduled.prompt, InputOrigin.APPLICATION
                        )

    async def _send(self, session: Session, prompt: str, origin: InputOrigin) -> None:
        result = await session.run(UserMessage(prompt, origin=origin))
        user = prompt if origin is InputOrigin.USER else ""
        await self._conversation.record_exchange(user, result.text, None)
        if self._on_reply is not None:
            self._on_reply(result.text)


class Calculator(Plugin):
    @tool(description="Add two integers.", readonly=True)
    def add(self, left: int, right: int) -> int:
        return left + right


def cara_host(
    model: Model | str,
    *,
    plugins: Iterable[Plugin] = (),
    host_plugins: Iterable[Plugin] = (),
    conversation_store: ConversationStore | None = None,
    conversation_settings: ConversationSettings | None = None,
) -> list[Plugin]:
    proactive_prompts = ProactivePrompts()
    session_plugins: list[Plugin] = [
        Service(ProactivePrompts, proactive_prompts),
        *plugins,
    ]
    if conversation_store is not None:
        conversation_service = Service(ConversationStore, conversation_store)
        session_plugins.append(conversation_service)
    conversation_agent = Agent(model=model, plugins=session_plugins)
    conversation_host = ConversationHost(
        conversation_agent,
        proactive_prompts,
        conversation_store=conversation_store,
        conversation_settings=conversation_settings,
    )
    return [conversation_host, *host_plugins]
