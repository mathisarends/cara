import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, aclosing
from typing import override
from uuid import uuid4

from harnessed.integrations.openai_live import VoiceAgent

from cara.audio import AudioFormat, AudioFrame
from cara.situation import VOICE_ORIGIN, VoiceOrigin
from cara.speech import SpeechSynthesis
from cara.voice import spoken as backend

from .conversation import LiveConversation
from .media import INPUT_FORMAT, OUTPUT_FORMAT
from .settings import OpenAILiveSettings

logger = logging.getLogger(__name__)

type AnnouncementVoice = Callable[[], AbstractAsyncContextManager[SpeechSynthesis]]


class LiveTurns(backend.VoiceBackend):
    def __init__(
        self,
        voice_agent: VoiceAgent,
        *,
        live_settings: OpenAILiveSettings,
        speech_start_timeout_seconds: float,
        announcement_voice: AnnouncementVoice,
        on_speech: Callable[[VoiceOrigin], None] | None = None,
    ) -> None:
        self._voice_agent = voice_agent
        self._live_settings = live_settings
        self._speech_start_timeout_seconds = speech_start_timeout_seconds
        self._announcement_voice = announcement_voice
        self._on_speech = on_speech
        self._events: asyncio.Queue[backend.BackendEvent] = asyncio.Queue()
        self._audio: asyncio.Queue[backend.BackendAudio] = asyncio.Queue(maxsize=16)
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

    async def playback_completed(self, turn: backend.TurnRef) -> None:
        if self._turn != turn:
            return
        self._events.put_nowait(backend.TurnCompleted(turn))
        self._turn = None
        if not self._follow_up:
            await self._stop()
            self._end("completed")
            return
        started = await self._start(self._room_id)
        self._events.put_nowait(backend.TurnStarted(started.turn))

    async def interrupt(
        self, turn: backend.TurnRef, interruption: backend.Interruption | None
    ) -> None:
        if self._turn != turn:
            return
        self._turn = None
        if interruption is not None and self._conversation is not None:
            await self._conversation.interrupt(turn, interruption.played_seconds)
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
        self._audio.shutdown(immediate=True)
        self._events.put_nowait(backend.SessionClosed("closed"))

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
            self._events.put_nowait(backend.ConversationStarted())
        elif self._room_id != room_id or self._conversation is None:
            await self._stop()
        self._room_id = room_id
        self._follow_up = follow_up
        self._input_ended = False
        turn_id = uuid4()
        turn = backend.TurnRef(turn_id)
        self._turn = turn
        if self._conversation is not None:
            self._conversation.begin(turn)
        else:
            origin = VoiceOrigin(room_id) if room_id is not None else None
            if not verbatim:
                self._conversation = LiveConversation(
                    self._voice_agent,
                    self._events,
                    self._audio,
                    live_settings=self._live_settings,
                    speech_start_timeout_seconds=self._speech_start_timeout_seconds,
                    on_speech=self._on_speech,
                    origin=origin,
                )
                self._conversation.begin(turn, listening=prompt is None)
            self._task = asyncio.create_task(
                self._run(origin, prompt), name=f"live-{turn_id}"
            )
        return backend.StartedTurn(turn)

    async def _run(self, origin: VoiceOrigin | None, prompt: str | None) -> None:
        token = VOICE_ORIGIN.set(origin)
        try:
            if self._conversation is None:
                if prompt is None or self._turn is None:
                    raise RuntimeError("Missing announcement")
                await self._announce(self._turn, prompt)
                return
            await self._conversation.run(prompt)
            if self._turn is not None:
                self._discard(self._turn)
        except Exception as error:
            logger.exception("Live conversation failed")
            if self._turn is not None:
                failure = backend.TurnFailed(self._turn, _failure_message(error))
                self._events.put_nowait(failure)
            self._end("error")
        finally:
            VOICE_ORIGIN.reset(token)

    async def _announce(self, turn: backend.TurnRef, prompt: str) -> None:
        self._events.put_nowait(backend.AssistantTextStarted(turn))
        async with (
            self._announcement_voice() as voice,
            aclosing(_phrase(prompt)) as phrases,
        ):
            if voice.output_format != self.output_format:
                raise ValueError("Announcement and live audio formats must match")
            async with aclosing(voice.synthesize(phrases)) as audio:
                async for pcm in audio:
                    frame = backend.BackendAudioFrame(turn, pcm)
                    await self._audio.put(frame)
        end = backend.BackendAudioEnd(turn)
        await self._audio.put(end)

    async def _stop(self) -> None:
        task = self._task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._task = None
        self._conversation = None

    def _discard(self, turn: backend.TurnRef) -> None:
        self._events.put_nowait(backend.TurnDiscarded(turn))
        self._end("inactivity")

    def _end(self, reason: str) -> None:
        self._turn = None
        self._task = None
        self._conversation = None
        self._events.put_nowait(backend.ConversationEnded(reason))


async def _phrase(prompt: str) -> AsyncGenerator[str]:
    yield prompt


def _failure_message(error: Exception) -> str:
    while isinstance(error, ExceptionGroup) and len(error.exceptions) == 1:
        error = error.exceptions[0]
    return str(error)
