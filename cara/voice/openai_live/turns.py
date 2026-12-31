import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from typing import override
from uuid import uuid4

from cara.agent import Conversation
from cara.audio import AudioFormat, AudioFrame
from cara.situation import VOICE_ORIGIN, VoiceOrigin
from cara.voice import backend

from .conversation import LiveConversation
from .effect import VoiceEffect
from .media import INPUT_FORMAT, OUTPUT_FORMAT, OpenCall

logger = logging.getLogger(__name__)


class LiveTurns(backend.VoiceBackend):
    def __init__(
        self,
        open_call: OpenCall,
        agent_conversation: Conversation,
        *,
        speech_start_timeout_seconds: float,
        guest_call: OpenCall | None = None,
        voice_effect: VoiceEffect | None = None,
        on_speech: Callable[[VoiceOrigin], None] | None = None,
    ) -> None:
        self._open_call = open_call
        self._guest_call = guest_call
        self._agent_conversation = agent_conversation
        self._speech_start_timeout_seconds = speech_start_timeout_seconds
        self._voice_effect = voice_effect
        self._on_speech = on_speech
        self._streams = backend.BackendStreams(audio_capacity=16)
        self._turn: backend.TurnRef | None = None
        self._conversation: LiveConversation | None = None
        self._task: asyncio.Task[None] | None = None
        self._input_ended = False
        self._room_id: str | None = None
        self._follow_up = True
        self._closed = False

    @property
    def input_format(self) -> AudioFormat:
        return INPUT_FORMAT

    @property
    def output_format(self) -> AudioFormat:
        return OUTPUT_FORMAT

    @property
    def speech_prebuffer_seconds(self) -> float:
        return 0.06

    def events(self) -> AsyncIterator[backend.BackendEvent]:
        return self._streams.events()

    def output_audio(self) -> AsyncIterator[backend.BackendAudio]:
        return self._streams.output_audio()

    async def start_turn(self, request: backend.StartTurn) -> backend.StartedTurn:
        return await self._start(request.room_id)

    async def start_assistant_turn(
        self,
        prompt: str,
        *,
        room_id: str | None = None,
        follow_up: bool = True,
        verbatim: bool = False,
    ) -> backend.StartedTurn:
        return await self._start(
            room_id, prompt=prompt, follow_up=follow_up, verbatim=verbatim
        )

    async def send_input(self, turn: backend.TurnRef, frame: AudioFrame) -> None:
        if (
            self._turn == turn
            and self._conversation is not None
            and not self._input_ended
        ):
            self._conversation.send(frame.pcm)

    @override
    async def end_input(self, turn: backend.TurnRef, next_sequence: int) -> None:
        if self._turn == turn:
            self._input_ended = True

    async def playback_completed(
        self, turn: backend.TurnRef, *, follow_up_room: str | None = None
    ) -> None:
        if self._turn != turn:
            return
        if self._conversation is not None:
            await self._conversation.delivered()
        completed = backend.TurnCompleted(turn)
        self._streams.emit(completed)
        self._turn = None
        reset = self._guest_call is None and self._agent_conversation.context_reset
        if not self._follow_up or reset:
            await self._stop()
            self._end("completed")
            return
        if follow_up_room is None:
            follow_up_room = self._room_id
        started = await self._start(follow_up_room)
        started_event = backend.TurnStarted(started.turn)
        self._streams.emit(started_event)

    async def interrupt(
        self, turn: backend.TurnRef, interruption: backend.Interruption | None
    ) -> None:
        if self._turn != turn:
            return
        self._turn = None
        if interruption is not None and self._conversation is not None:
            await self._conversation.interrupt(interruption.played_seconds)
            return
        await self._stop()
        self._end("interrupted")

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._task is not None:
            await self._stop()
            self._end("closed")
        self._streams.close()

    async def _start(
        self,
        room_id: str | None,
        *,
        prompt: str | None = None,
        follow_up: bool = True,
        verbatim: bool = False,
    ) -> backend.StartedTurn:
        if self._closed:
            raise RuntimeError("The voice session is closed")
        if self._turn is not None:
            raise backend.TurnAlreadyActiveError("A voice turn is already active")
        if self._task is None:
            started_conversation = backend.ConversationStarted()
            self._streams.emit(started_conversation)
        elif (
            prompt is not None
            or self._guest_call is not None
            or self._room_id != room_id
            or self._agent_conversation.context_reset
        ):
            await self._stop()
        self._room_id = room_id
        self._follow_up = follow_up
        self._input_ended = False
        turn_id = uuid4()
        turn = backend.TurnRef(turn_id)
        self._turn = turn
        if self._conversation is not None:
            self._conversation.begin(turn)
            return backend.StartedTurn(turn)
        origin = VoiceOrigin(room_id) if room_id is not None else None
        guest = self._guest_call if prompt is None else None
        open_call = self._open_call if guest is None else guest
        history = self._agent_conversation if guest is None else None
        conversation = LiveConversation(
            open_call,
            self._streams,
            history,
            speech_start_timeout_seconds=self._speech_start_timeout_seconds,
            voice_effect=self._voice_effect,
            on_speech=self._on_speech,
            origin=origin,
        )
        conversation.begin(turn, listening=prompt is None)
        self._conversation = conversation
        running = self._run(conversation, prompt, origin=origin, verbatim=verbatim)
        self._task = asyncio.create_task(running, name=f"live-{turn_id}")
        return backend.StartedTurn(turn)

    async def _run(
        self,
        conversation: LiveConversation,
        prompt: str | None,
        *,
        origin: VoiceOrigin | None,
        verbatim: bool,
    ) -> None:
        token = VOICE_ORIGIN.set(origin)
        try:
            await conversation.run(prompt, verbatim=verbatim)
            if self._turn is not None:
                self._discard(self._turn)
        except Exception as error:
            logger.exception("Live conversation failed")
            if self._turn is not None:
                failure = backend.TurnFailed(self._turn, _failure_message(error))
                self._streams.emit(failure)
            self._end("error")
        finally:
            VOICE_ORIGIN.reset(token)

    async def _stop(self) -> None:
        task = self._task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._task = None
        self._conversation = None

    def _discard(self, turn: backend.TurnRef) -> None:
        discarded = backend.TurnDiscarded(turn)
        self._streams.emit(discarded)
        self._end("inactivity")

    def _end(self, reason: str) -> None:
        self._turn = None
        self._task = None
        self._conversation = None
        ended = backend.ConversationEnded(reason)
        self._streams.emit(ended)


def _failure_message(error: Exception) -> str:
    while isinstance(error, ExceptionGroup) and len(error.exceptions) == 1:
        error = error.exceptions[0]
    return str(error)
