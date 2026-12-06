import asyncio
import logging
from abc import abstractmethod
from collections.abc import Iterable
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from types import TracebackType
from typing import Self

from .music import MusicControl
from .ports import AudioOutput
from .settings import AudioOutputSettings
from .volume import VolumeControl

logger = logging.getLogger(__name__)


class Speaker(AudioOutput):
    """A named output Cara speaks through; it is connected while entered.

    Entering reaches the device, such as a sound card or a network speaker,
    and leaving releases it. A speaker that can change its playback volume
    also implements ``VolumeControl``, and one that plays music by itself
    ``MusicControl``.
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
    """The speaker Cara speaks through, which she can switch to another listed one.

    Each speaker connects when it is first selected or its volume is asked
    for, so a speaker that is unreachable or a sound card the host lacks does
    not stop Cara until someone picks it. Connected speakers stay connected
    until the switchable output closes.

    A switch applies when the next playback starts: audio that is already
    playing finishes on the previous speaker, which then stops.
    """

    def __init__(self, speakers: Iterable[Speaker], default: str) -> None:
        self._speakers = {speaker.settings.name: speaker for speaker in speakers}
        self._selected = self._speaker(default).settings
        self._connected: set[str] = set()
        self._active: Speaker | None = None
        self._resources = AsyncExitStack()
        self._connect_lock = asyncio.Lock()

    async def __aenter__(self) -> Self:
        self._active = await self._connect(self._selected.name)
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self._active = None
        self._connected.clear()
        await self._resources.aclose()

    @property
    def options(self) -> tuple[AudioOutputSettings, ...]:
        return tuple(speaker.settings for speaker in self._speakers.values())

    @property
    def selected(self) -> AudioOutputSettings:
        return self._selected

    async def select(self, name: str) -> AudioOutputSettings:
        """Play through the speaker called ``name`` from the next playback on.

        Raises ``KeyError`` for an unlisted name and whatever the speaker raises
        when it cannot connect; the selection stays unchanged in both cases.
        """
        speaker = await self._connect(name)
        self._selected = speaker.settings
        return self._selected

    async def volume_control(self, name: str) -> VolumeControl | None:
        """Connect the speaker called ``name`` and return its volume, if it has one."""
        speaker = await self._connect(name)
        if isinstance(speaker, VolumeControl):
            return speaker
        return None

    async def music_control(self, name: str) -> MusicControl | None:
        """Connect the speaker called ``name`` and return its music control, if it has one."""
        speaker = await self._connect(name)
        if isinstance(speaker, MusicControl):
            return speaker
        return None

    @property
    def is_playing(self) -> bool:
        return self._current.is_playing

    def duck_while_listening(self) -> AbstractAsyncContextManager[None]:
        return self._speaker(self._selected.name).duck_while_listening()

    async def wait_for_playout(self) -> None:
        await self._current.wait_for_playout()

    async def start(self, *, sample_rate: int, channels: int) -> None:
        selected = self._speaker(self._selected.name)
        previous = self._current
        if selected is not previous:
            self._active = selected
            await _stop_previous(previous)
        await selected.start(sample_rate=sample_rate, channels=channels)

    async def stop(self) -> None:
        await self._current.stop()

    async def play_chunk(self, chunk: bytes) -> None:
        await self._current.play_chunk(chunk)

    async def finish_response(self) -> None:
        await self._current.finish_response()

    async def clear_buffer(self) -> None:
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

    async def _connect(self, name: str) -> Speaker:
        speaker = self._speaker(name)
        async with self._connect_lock:
            # A speaker that fails to connect is not remembered, so the next
            # selection tries again.
            if name not in self._connected:
                await self._resources.enter_async_context(speaker)
                self._connected.add(name)
            return speaker


async def _stop_previous(output: AudioOutput) -> None:
    try:
        await output.stop()
    except Exception:
        logger.exception("Could not stop the previous audio output.")
