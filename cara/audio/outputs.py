import asyncio
import logging
from abc import abstractmethod
from collections.abc import AsyncGenerator, Iterable
from contextlib import AsyncExitStack, asynccontextmanager
from types import TracebackType
from typing import Self

from .ports import AudioOutput
from .settings import AudioOutputSettings
from .volume import VolumeControl

logger = logging.getLogger(__name__)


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
    """The speaker Cara speaks through, which she can switch to another listed one.

    Each speaker connects when it is first selected or its volume is asked
    for, so a speaker that is unreachable or a sound card the host lacks does
    not stop Cara until someone picks it. Connected speakers stay connected
    until the switchable output closes.

    A switch applies when the next playback starts: audio that is already
    playing finishes on the previous speaker, which then stops.

    While the user speaks, the selected speaker lowers its background
    playback, and so does the speaker that plays music where the user is,
    such as a Sonos next to a speakerphone Cara speaks through.
    """

    def __init__(self, speakers: Iterable[Speaker], default: str) -> None:
        self._speakers = {speaker.settings.name: speaker for speaker in speakers}
        self._selected = self._speaker(default).settings
        self._music_output: str | None = None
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

    async def select(
        self, name: str, music_output: str | None = None
    ) -> AudioOutputSettings:
        """Play through the speaker called ``name`` from the next playback on.

        ``music_output`` names the speaker that plays music where the user
        listens; it is ducked along with ``name`` while the user speaks.

        Raises ``KeyError`` for an unlisted name and whatever the speaker raises
        when it cannot connect; the selection stays unchanged in both cases.
        """
        if music_output is not None:
            self._speaker(music_output)
        speaker = await self._connect(name)
        self._selected = speaker.settings
        self._music_output = music_output
        return self._selected

    async def volume_control(self, name: str) -> VolumeControl | None:
        """Connect the speaker called ``name`` and return its volume, if it has one."""
        speaker = await self._connect(name)
        if isinstance(speaker, VolumeControl):
            return speaker
        return None

    @property
    def is_playing(self) -> bool:
        return self._current.is_playing

    @asynccontextmanager
    async def duck_while_listening(self) -> AsyncGenerator[None]:
        selected = self._speaker(self._selected.name)
        async with AsyncExitStack() as ducking:
            await ducking.enter_async_context(selected.duck_while_listening())
            music_speaker = await self._music_speaker()
            if music_speaker is not None and music_speaker is not selected:
                await ducking.enter_async_context(music_speaker.duck_while_listening())
            yield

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

    async def _music_speaker(self) -> Speaker | None:
        name = self._music_output
        if name is None:
            return None
        try:
            return await self._connect(name)
        # Each output strategy fails in its own way, such as an unreachable
        # speaker; the user is heard all the same, only the music stays up.
        except Exception:
            logger.exception("Could not connect %s to lower its music", name)
            return None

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
