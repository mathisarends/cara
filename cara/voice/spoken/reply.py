import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from dataclasses import dataclass

from harnessed.events.stream import StreamItem

from cara.agent import LiveThread, ThreadState
from cara.situation import VOICE_ORIGIN, VoiceOrigin
from cara.speech import SpeakerMatch
from cara.voice.acknowledgement import Acknowledge
from cara.voice.fast_path import CommandCatalog, VoiceCommand

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class HeardRequest:
    transcript: str
    room_id: str | None
    speaker: SpeakerMatch | None

    @property
    def speaker_name(self) -> str | None:
        return self.speaker.name if self.speaker is not None else None

    @property
    def origin(self) -> VoiceOrigin | None:
        if self.room_id is None:
            return None
        return VoiceOrigin(self.room_id, self.speaker_name)


@dataclass(frozen=True, slots=True)
class Reply:
    request: HeardRequest
    steering: bool = False
    acknowledgement: asyncio.Task[str | None] | None = None
    answer: AsyncGenerator[StreamItem[None]] | None = None
    command: VoiceCommand | None = None

    async def cancel_acknowledgement(self) -> None:
        if self.acknowledgement is not None:
            self.acknowledgement.cancel()
            await asyncio.gather(self.acknowledgement, return_exceptions=True)


class ReplyPreparation:
    def __init__(
        self, live_thread: LiveThread, acknowledge: Acknowledge | None
    ) -> None:
        self._live_thread = live_thread
        self._acknowledge = acknowledge
        self._last_request: HeardRequest | None = None

    def remember(self, request: HeardRequest) -> None:
        self._last_request = request

    def forget(self) -> None:
        self._last_request = None

    async def prepare(
        self,
        request: HeardRequest,
        commands: CommandCatalog,
        *,
        barge_in: bool,
        speculate: bool,
    ) -> Reply:
        if command := commands.match(request.transcript):
            return Reply(request, command=command)
        steering = barge_in and self._continues_last_request(request)
        acknowledgement = None
        if self._acknowledge is not None:
            acknowledgement = asyncio.create_task(
                self._acknowledge(request.transcript, steering=steering)
            )
        reply = Reply(request, steering, acknowledgement)
        if not speculate or steering:
            return reply
        try:
            answer = await self.begin_answer(reply, tentative=True)
        except BaseException:
            if acknowledgement is not None:
                acknowledgement.cancel()
            if self._live_thread.state is ThreadState.RUNNING:
                await self._live_thread.withdraw()
            raise
        return Reply(request, steering, acknowledgement, answer)

    def _continues_last_request(self, request: HeardRequest) -> bool:
        last = self._last_request
        if last is None or self._live_thread.state is not ThreadState.PAUSED:
            return False
        return (last.room_id, last.speaker_name) == (
            request.room_id,
            request.speaker_name,
        )

    async def begin_answer(
        self, reply: Reply, *, tentative: bool = False
    ) -> AsyncGenerator[StreamItem[None]]:
        transcript = reply.request.transcript
        token = VOICE_ORIGIN.set(reply.request.origin)
        try:
            if reply.steering:
                return await self._live_thread.resume(transcript)
            await self._live_thread.stop()
            return await self._live_thread.start(transcript, tentative=tentative)
        finally:
            VOICE_ORIGIN.reset(token)

    async def discard(self, reply: Reply) -> None:
        await reply.cancel_acknowledgement()
        if reply.answer is not None:
            await reply.answer.aclose()
            await self._live_thread.withdraw()


class EarlyReply:
    def __init__(
        self,
        prepare: Callable[[str], Coroutine[None, None, Reply]],
        discard: Callable[[Reply], Awaitable[None]],
        *,
        enabled: bool,
    ) -> None:
        self._prepare = prepare
        self._discard = discard
        self._enabled = enabled
        self._transcript: str | None = None
        self._preparation: asyncio.Task[Reply] | None = None

    async def begin(self, transcript: str) -> None:
        if not self._enabled:
            return
        await self.withdraw()
        self._transcript = transcript
        self._preparation = asyncio.create_task(self._prepare(transcript))

    async def take(self, transcript: str) -> Reply | None:
        if not self._enabled:
            return None
        preparation = self._preparation
        if preparation is None or self._transcript != transcript:
            await self.withdraw()
            logger.info("Reply was not prepared before the end of the turn")
            return None
        self._preparation = None
        self._transcript = None
        reply = await preparation
        logger.info("Reply was prepared before the end of the turn")
        return reply

    async def withdraw(self) -> None:
        preparation = self._preparation
        self._preparation = None
        self._transcript = None
        if preparation is None:
            return
        preparation.cancel()
        await asyncio.wait((preparation,))
        if preparation.cancelled():
            return
        error = preparation.exception()
        if error is not None:
            logger.error(
                "Could not prepare the reply before the end of the turn",
                exc_info=error,
            )
            return
        reply = preparation.result()
        await self._discard(reply)
