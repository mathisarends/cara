import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from enum import Enum, auto
from typing import Any

from harnessed.events import (
    ApprovalNeededEvent,
    SessionStatus,
    SessionStatusChangedEvent,
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
)
from harnessed.events.stream import StreamItem
from harnessed.models import InputOrigin, UserMessage
from harnessed.openai_live import (
    DelegationEvent,
    ReplyChannel,
    SocketVoiceStream,
    Speaker,
    SpeechDeltaEvent,
    VoiceDeliveryFailedEvent,
    VoiceStream,
)

from cara.agent import Conversation
from cara.situation import VoiceOrigin
from cara.voice import audible_pcm, backend

from .effect import VoiceEffect, voice_filter
from .interruption import interruption_notice
from .media import OUTPUT_FORMAT, MicrophoneTrack, OpenCall
from .prompts import read_aloud

logger = logging.getLogger(__name__)

_WARNING_SECONDS = 2.0
_REPLY_TIMEOUT_SECONDS = 30.0
_SPEECH_PAUSE_SECONDS = 1.2
_TAIL_GAP_SECONDS = 0.15
_ACCEPT_SECONDS = 5.0


class LiveConversation:
    def __init__(
        self,
        open_call: OpenCall,
        streams: backend.BackendStreams,
        agent_conversation: Conversation | None,
        *,
        speech_start_timeout_seconds: float,
        voice_effect: VoiceEffect | None,
        on_speech: Callable[[VoiceOrigin], None] | None,
        origin: VoiceOrigin | None,
    ) -> None:
        self._open_call = open_call
        self._streams = streams
        self._agent_conversation = agent_conversation
        self._speech_start_timeout_seconds = speech_start_timeout_seconds
        self._voice_effect = voice_effect
        self._on_speech = on_speech
        self._origin = origin
        self._microphone = MicrophoneTrack()
        self._stream: VoiceStream | SocketVoiceStream | None = None
        self._delegation_id: str | None = None
        self._interruption: str | None = None
        self._turn: backend.TurnRef | None = None
        self._phase = _Phase.LISTENING
        self._working = False
        self._last_interrupted_audio: float | None = None
        self._user_text: list[str] = []
        self._text: list[str] = []
        self._audio_bytes = 0
        self._timeout: asyncio.Timeout | None = None
        self._changed = asyncio.Event()

    def begin(self, turn: backend.TurnRef, *, listening: bool = True) -> None:
        self._turn = turn
        self._filter_speech = voice_filter(
            self._voice_effect, OUTPUT_FORMAT.sample_rate
        )
        self._delegation_id = None
        self._phase = _Phase.LISTENING if listening else _Phase.WAITING
        self._user_text.clear()
        self._text.clear()
        self._audio_bytes = 0
        self._changed.set()

    def send(self, pcm: bytes) -> None:
        if self._turn is not None and self._phase in (_Phase.LISTENING, _Phase.HEARING):
            self._microphone.append(pcm)

    async def delivered(self) -> None:
        await self._record("".join(self._text))

    async def interrupt(self, played_seconds: float) -> None:
        stream = self._stream
        if self._turn is not None and self._audio_bytes:
            self._last_interrupted_audio = asyncio.get_running_loop().time()
        self._turn = None
        self._microphone.clear()
        self._changed.set()
        if stream is None:
            return
        text = "".join(self._text)
        duration = self._audio_bytes / (
            OUTPUT_FORMAT.sample_rate * OUTPUT_FORMAT.sample_width
        )
        heard = ""
        if duration and played_seconds:
            length = int(len(text) * min(played_seconds / duration, 1.0))
            heard = text if length >= len(text) else text[:length].rpartition(" ")[0]
        notice = interruption_notice(text, heard)
        stream.session.observe(notice, source="voice_interruption")
        self._interruption = notice.text
        self._changed.set()
        await self._record(heard)

    async def run(self, prompt: str | None, *, verbatim: bool) -> None:
        async with self._open_call(self._microphone) as call:
            self._stream = call.stream
            if prompt is not None and verbatim:
                receipt = await call.stream.live.instructions.append(read_aloud(prompt))
                await receipt.wait(timeout_seconds=_ACCEPT_SECONDS)
            elif prompt is not None:
                message = UserMessage(prompt, origin=InputOrigin.APPLICATION)
                await call.stream.session.steer(message)
            async with asyncio.TaskGroup() as group:
                events = group.create_task(self._read_events(call.stream))
                audio = group.create_task(self._read_audio(call.audio))
                await self._watch(call.stream)
                events.cancel()
                audio.cancel()

    async def _record(self, heard: str) -> None:
        if self._agent_conversation is None:
            return
        room = self._origin.room_id if self._origin is not None else None
        await self._agent_conversation.record_exchange(
            "".join(self._user_text), heard, room
        )

    async def _watch(self, stream: VoiceStream | SocketVoiceStream) -> None:
        while True:
            self._changed.clear()
            if self._interruption is not None:
                context, self._interruption = self._interruption, None
                await stream.live.thinking.append(context)
            deadline = asyncio.timeout(None)
            try:
                async with deadline:
                    self._timeout = deadline
                    if self._turn is not None:
                        self._reset_timeout()
                    await self._wait_for_change(deadline)
                continue
            except TimeoutError:
                if not deadline.expired():
                    raise
            finally:
                self._timeout = None
            turn = self._turn
            if turn is None or self._changed.is_set():
                continue
            if self._phase is _Phase.LISTENING:
                return
            if self._phase is not _Phase.SPEAKING:
                raise TimeoutError("GPT-Live did not finish its reply")
            self._turn = None
            end = backend.BackendAudioEnd(turn)
            await self._streams.send_audio(end)

    async def _wait_for_change(self, deadline: asyncio.Timeout) -> None:
        turn = self._turn
        expires_at = deadline.when()
        loop = asyncio.get_running_loop()
        if (
            turn is None
            or self._phase is not _Phase.LISTENING
            or expires_at is None
            or expires_at - loop.time() <= _WARNING_SECONDS
        ):
            await self._changed.wait()
            return

        def warn() -> None:
            if (
                self._turn == turn
                and self._phase is _Phase.LISTENING
                and loop.time() < expires_at
            ):
                self._streams.emit(backend.InputTimeoutWarning(turn, expires_at))

        timer = loop.call_at(expires_at - _WARNING_SECONDS, warn)
        try:
            await self._changed.wait()
        finally:
            timer.cancel()

    async def _read_events(self, stream: VoiceStream | SocketVoiceStream) -> None:
        async for event in stream:
            if isinstance(event, ApprovalNeededEvent):
                await stream.session.approvals.deny(event.request_id)
            else:
                self._handle(event)
        result = await stream.result()
        raise ConnectionError(f"GPT-Live closed the conversation ({result.reason})")

    def _handle(self, event: StreamItem[Any]) -> None:
        if isinstance(event, SessionStatusChangedEvent):
            self._on_status(event.status)
        if isinstance(event, VoiceDeliveryFailedEvent):
            self._delivery_failed(event)
        turn = self._turn
        if turn is None:
            return
        match event:
            case SpeechDeltaEvent(speaker=Speaker.USER, text=text):
                self._user_text.append(text)
                self._on_user_speech(turn)
            case DelegationEvent(delegation_id=delegation_id):
                self._delegation_id = delegation_id
                self._respond(turn)
                self._phase = _Phase.WAITING
                self._reset_timeout()
            case SpeechDeltaEvent(speaker=Speaker.VOICE, text=text) if (
                self._phase is not _Phase.LISTENING
            ):
                self._text.append(text)
                self._reset_timeout()
            case ToolCallRequestedEvent(call=call):
                tool_started = backend.AssistantToolStarted(turn, call.name)
                self._streams.emit(tool_started)
            case ToolCallFinishedEvent(call=call):
                tool_completed = backend.AssistantToolCompleted(turn, call.name)
                self._streams.emit(tool_completed)

    def _delivery_failed(self, event: VoiceDeliveryFailedEvent) -> None:
        if (
            event.channel is ReplyChannel.SPOKEN
            and self._turn is not None
            and self._delegation_id == event.delegation_id
        ):
            raise ConnectionError(f"GPT-Live rejected the reply ({event.code})")
        logger.warning("GPT-Live rejected a %s update (%s)", event.channel, event.code)

    def _on_status(self, status: SessionStatus) -> None:
        self._working = status is not SessionStatus.IDLE
        if self._turn is None or self._phase is _Phase.LISTENING:
            return
        if self._working and self._phase is _Phase.SPEAKING:
            self._phase = _Phase.WAITING
        self._reset_timeout()

    def _on_user_speech(self, turn: backend.TurnRef) -> None:
        if self._phase is _Phase.LISTENING:
            self._phase = _Phase.HEARING
            speech_started = backend.InputSpeechStarted(turn)
            self._streams.emit(speech_started)
            if self._on_speech is not None and self._origin is not None:
                self._on_speech(self._origin)
        if self._phase is _Phase.HEARING:
            self._reset_timeout()

    async def _read_audio(self, audio: AsyncIterator[bytes]) -> None:
        async for pcm in audio:
            turn = self._turn
            active = audible_pcm(pcm)
            if self._last_interrupted_audio is not None:
                now = asyncio.get_running_loop().time()
                if now - self._last_interrupted_audio < _TAIL_GAP_SECONDS:
                    if active:
                        self._last_interrupted_audio = now
                    continue
                self._last_interrupted_audio = None
            if turn is None or self._phase is _Phase.LISTENING:
                continue
            if active:
                self._respond(turn)
                if not self._audio_bytes:
                    text_started = backend.AssistantTextStarted(turn)
                    self._streams.emit(text_started)
                self._phase = _Phase.SPEAKING
                self._reset_timeout()
            if self._phase is _Phase.SPEAKING:
                self._audio_bytes += len(pcm)
                frame = backend.BackendAudioFrame(turn, self._filter_speech(pcm))
                await self._streams.send_audio(frame)
        raise ConnectionError("GPT-Live stopped sending audio")

    def _respond(self, turn: backend.TurnRef) -> None:
        if self._phase in (_Phase.LISTENING, _Phase.HEARING):
            self._microphone.clear()
            transcript = backend.TranscriptCompleted(turn)
            self._streams.emit(transcript)

    def _reset_timeout(self) -> None:
        timeout = self._timeout
        if timeout is None or timeout.expired():
            return
        if self._phase is _Phase.LISTENING:
            seconds = self._speech_start_timeout_seconds
        elif self._working:
            timeout.reschedule(None)
            return
        elif self._phase is _Phase.SPEAKING:
            seconds = _SPEECH_PAUSE_SECONDS
        else:
            seconds = _REPLY_TIMEOUT_SECONDS
        timeout.reschedule(asyncio.get_running_loop().time() + seconds)


class _Phase(Enum):
    LISTENING = auto()
    HEARING = auto()
    WAITING = auto()
    SPEAKING = auto()
