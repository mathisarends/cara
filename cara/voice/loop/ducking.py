import asyncio
from time import monotonic

from cara.audio import AudioOutput, Ducking, PlayoutClock

_THINKING_DELAY_SECONDS = 1.0
_FOLLOW_UP_GRACE_SECONDS = 0.2


class ConversationDucking:
    def __init__(self, audio_output: AudioOutput) -> None:
        self._audio_output = audio_output
        self._level = Ducking.OFF
        self._timer: asyncio.TimerHandle | None = None
        self._applying: asyncio.Task[None] | None = None

    async def music_playing(self) -> bool:
        return await self._audio_output.music_playing()

    async def speech(self) -> None:
        await self._change(Ducking.SPEECH)

    def waiting(self, clock: PlayoutClock | None = None) -> None:
        if self._level is not Ducking.SPEECH:
            return
        delay = _THINKING_DELAY_SECONDS
        if clock is not None:
            end = clock.ends_at
            if end is None:
                return
            delay += max(0.0, end - monotonic())
        self._schedule(Ducking.THINKING, delay)

    def finish_playback(self) -> None:
        self._schedule(Ducking.OFF, _FOLLOW_UP_GRACE_SECONDS)

    async def stop(self) -> None:
        await self._change(Ducking.OFF)

    async def _change(self, level: Ducking) -> None:
        self._cancel_timer()
        if self._applying is not None:
            await asyncio.shield(self._applying)
        if self._level is not level:
            applying = self._apply(level)
            await asyncio.shield(applying)

    def _schedule(self, level: Ducking, delay_seconds: float) -> None:
        self._cancel_timer()
        loop = asyncio.get_running_loop()
        self._timer = loop.call_later(delay_seconds, self._apply, level)

    def _apply(self, level: Ducking) -> asyncio.Task[None]:
        self._timer = None
        self._level = level
        self._applying = asyncio.create_task(self._audio_output.set_ducking(level))
        return self._applying

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
