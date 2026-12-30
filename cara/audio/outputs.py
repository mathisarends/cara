from __future__ import annotations

import asyncio
import logging
from abc import abstractmethod
from collections.abc import Callable, Iterable
from contextlib import AsyncExitStack
from time import monotonic
from types import TracebackType
from typing import Self

from .playout import PlayoutClock
from .ports import AudioOutput, Ducking
from .settings import AudioOutputSettings
from .volume import VolumeControl

logger = logging.getLogger(__name__)

_BYTES_PER_SAMPLE = 2
_HANDOVER_REWIND_SECONDS = 1.0


class Speaker(AudioOutput):
    """A named output Cara speaks through; it is connected while entered.

    Entering reaches the device, such as a sound card or a network speaker,
    and leaving releases it. A speaker that can change its playback volume
    also implements ``VolumeControl``.
    """

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        return None

    @property
    @abstractmethod
    def settings(self) -> AudioOutputSettings:
        """The name and description the user and Cara know the speaker by."""


class SwitchableOutput(AudioOutput):
    def __init__(
        self,
        speakers: Iterable[Speaker],
        default: str,
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._clock = clock
        self._speakers = {speaker.settings.name: speaker for speaker in speakers}
        self._selected = self._speaker(default).settings
        self._music_output: str | None = None
        self._ducking = Ducking.OFF
        self._ducked: set[Speaker] = set()
        self._ducking_lock = asyncio.Lock()
        self._connected: set[str] = set()
        self._active: Speaker | None = None
        self._resources = AsyncExitStack()
        self._connect_lock = asyncio.Lock()
        self._switching = asyncio.Lock()
        self._playout: _Playout | None = None
        self._anchoring: asyncio.Task[None] | None = None
        self._finishing: asyncio.Task[None] | None = None

    async def __aenter__(self) -> Self:
        self._active = await self._connect(self._selected.name)
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        await self.set_ducking(Ducking.OFF)
        self._playout = None
        await self._stop_anchoring()
        self._active = None
        self._connected.clear()
        await self._resources.aclose()

    @property
    def options(self) -> tuple[AudioOutputSettings, ...]:
        return tuple(speaker.settings for speaker in self._speakers.values())

    @property
    def selected(self) -> AudioOutputSettings:
        return self._selected

    @property
    def active(self) -> AudioOutputSettings:
        return self._current.settings

    async def select(
        self, name: str, music_output: str | None = None
    ) -> AudioOutputSettings:
        if music_output is not None:
            self._speaker(music_output)
        speaker = await self._connect(name)
        async with self._ducking_lock:
            self._selected = speaker.settings
            self._music_output = music_output
            if self._ducking is not Ducking.OFF:
                await self._apply_ducking()
        return self._selected

    async def move(
        self, name: str, music_output: str | None = None
    ) -> AudioOutputSettings:
        selected = await self.select(name, music_output)
        async with self._switching:
            speaker = self._speaker(name)
            playout = self._playout
            if playout is not None and speaker is not self._active:
                await self._hand_over(speaker, playout)
        return selected

    async def device_name_of(self, name: str) -> str | None:
        return await self._speaker(name).device_name()

    async def volume_control(self, name: str) -> VolumeControl | None:
        speaker = await self._connect(name)
        if isinstance(speaker, VolumeControl):
            return speaker
        return None

    @property
    def is_playing(self) -> bool:
        return self._current.is_playing

    @property
    def playout_started_at(self) -> float | None:
        return self._current.playout_started_at

    def set_gap_listener(self, listener: Callable[[bytes], None] | None) -> None:
        for speaker in self._speakers.values():
            speaker.set_gap_listener(listener)

    async def set_ducking(self, level: Ducking) -> None:
        async with self._ducking_lock:
            self._ducking = level
            await self._apply_ducking()

    async def music_playing(self) -> bool:
        for speaker in await self._room_speakers():
            if await speaker.music_playing():
                return True
        return False

    async def wait_for_playout(self) -> None:
        await self._current.wait_for_playout()

    async def start(self, *, sample_rate: int, channels: int) -> None:
        async with self._switching:
            selected = self._speaker(self._selected.name)
            previous = self._current
            if selected is not previous:
                self._active = selected
                await _stop_previous(previous)
            self._playout = None
            await self._stop_anchoring()
            await selected.start(sample_rate=sample_rate, channels=channels)
            self._playout = _Playout(sample_rate, channels)

    async def stop(self) -> None:
        async with self._switching:
            self._playout = None
            await self._current.stop()

    async def play_chunk(self, chunk: bytes) -> None:
        async with self._switching:
            speaker = self._current
            playout = self._playout
            if playout is not None:
                now = self._clock()
                playout.append(chunk, now)
                self._anchor(speaker, playout)
            await speaker.play_chunk(chunk)

    async def finish_response(self) -> None:
        while True:
            async with self._switching:
                speaker = self._current
                finishing = asyncio.create_task(speaker.finish_response())
                self._finishing = finishing
            try:
                await finishing
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is None or current.cancelling():
                    raise
                continue
            finally:
                if self._finishing is finishing:
                    self._finishing = None
            if speaker is self._current:
                self._playout = None
                return

    async def clear_buffer(self) -> None:
        async with self._switching:
            self._playout = None
            await self._current.clear_buffer()

    @property
    def _current(self) -> Speaker:
        if self._active is None:
            raise RuntimeError("Audio output is not open.")
        return self._active

    def _speaker(self, name: str) -> Speaker:
        speaker = self._speakers.get(name)
        if speaker is None:
            raise KeyError(name)
        return speaker

    async def _hand_over(self, speaker: Speaker, playout: _Playout) -> None:
        previous = self._current
        await speaker.start(sample_rate=playout.sample_rate, channels=playout.channels)
        now = self._clock()
        remaining = playout.unplayed(now)
        resumed = _Playout(playout.sample_rate, playout.channels)
        self._active = speaker
        self._playout = resumed
        await self._stop_anchoring()
        finishing = self._finishing
        if finishing is not None:
            finishing.cancel()
            await asyncio.gather(finishing, return_exceptions=True)
        await _stop_previous(previous)
        logger.info(
            "Moved speech from %s to %s with %.1f s left to play",
            previous.settings.name,
            speaker.settings.name,
            resumed.seconds(remaining),
        )
        if remaining:
            resumed.append(remaining, now)
            self._anchor(speaker, resumed)
            await speaker.play_chunk(remaining)

    def _anchor(self, speaker: Speaker, playout: _Playout) -> None:
        if self._anchoring is None:
            anchoring = _anchor_playout(speaker, playout, self._clock)
            self._anchoring = asyncio.create_task(anchoring)

    async def _stop_anchoring(self) -> None:
        anchoring, self._anchoring = self._anchoring, None
        if anchoring is not None and not anchoring.done():
            anchoring.cancel()
            await asyncio.gather(anchoring, return_exceptions=True)

    async def _apply_ducking(self) -> None:
        targets = set() if self._ducking is Ducking.OFF else await self._room_speakers()
        for previous in self._ducked - targets:
            await previous.set_ducking(Ducking.OFF)
        self._ducked = targets
        for speaker in targets:
            await speaker.set_ducking(self._ducking)

    async def _room_speakers(self) -> set[Speaker]:
        targets = {self._speaker(self._selected.name)}
        music = await self._music_speaker()
        if music is not None:
            targets.add(music)
        return targets

    async def _music_speaker(self) -> Speaker | None:
        name = self._music_output
        if name is None:
            return None
        try:
            return await self._connect(name)
        except Exception:
            logger.exception("Could not connect %s to lower its music", name)
            return None

    async def _connect(self, name: str) -> Speaker:
        speaker = self._speaker(name)
        async with self._connect_lock:
            if name not in self._connected:
                await self._resources.enter_async_context(speaker)
                self._connected.add(name)
            return speaker


class _Playout:
    def __init__(self, sample_rate: int, channels: int) -> None:
        self._sample_rate = sample_rate
        self._channels = channels
        self._pcm = bytearray()
        self._clock = PlayoutClock()

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    @property
    def channels(self) -> int:
        return self._channels

    def append(self, chunk: bytes, now: float) -> None:
        self._pcm += chunk
        self._clock.append(self.seconds(chunk), now)

    def began(self, now: float) -> None:
        self._clock.start(now)

    def unplayed(self, now: float) -> bytes:
        played_seconds = self._clock.played_seconds(now)
        resume_seconds = max(0.0, played_seconds - _HANDOVER_REWIND_SECONDS)
        offset = int(resume_seconds * self._sample_rate) * self._frame_size
        return bytes(self._pcm[offset:])

    def seconds(self, pcm: bytes) -> float:
        return len(pcm) / (self._sample_rate * self._frame_size)

    @property
    def _frame_size(self) -> int:
        return self._channels * _BYTES_PER_SAMPLE


async def _anchor_playout(
    speaker: Speaker, playout: _Playout, clock: Callable[[], float]
) -> None:
    try:
        await speaker.wait_for_playout()
    except Exception:
        logger.exception("Could not tell when %s began playing", speaker.settings.name)
        return
    started_at = speaker.playout_started_at
    playout.began(clock() if started_at is None else started_at)


async def _stop_previous(output: AudioOutput) -> None:
    try:
        await output.stop()
    except Exception:
        logger.exception("Could not stop the previous audio output.")
