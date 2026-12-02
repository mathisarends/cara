import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Iterable
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from types import TracebackType
from typing import Self

from cara.audio.ports import AudioOutput
from cara.audio.settings import AudioOutputSettings
from cara.audio.volume import VolumeControl

logger = logging.getLogger(__name__)


class AudioOutputFactory(ABC):
    """One strategy for playing audio, such as a sound card or a network speaker."""

    @property
    @abstractmethod
    def settings(self) -> AudioOutputSettings:
        """The name and description the user and Cara know the output by."""

    @abstractmethod
    async def open(self, resources: AsyncExitStack) -> AudioOutput:
        """Open the output, registering whatever must be closed on ``resources``.

        An output that can change its playback volume also implements
        ``VolumeControl``.
        """


class SwitchableOutput(AudioOutput):
    """The output Cara speaks through, which she can switch to another listed one.

    Each output opens when it is first selected or its volume is asked for, so
    a speaker that is unreachable or a sound card the host lacks does not stop
    Cara until someone picks it. Opened outputs stay open until the switchable
    output closes.

    A switch applies when the next playback starts: audio that is already
    playing finishes on the previous output, which then stops.
    """

    def __init__(
        self, output_factories: Iterable[AudioOutputFactory], default: str
    ) -> None:
        self._output_factories = {
            output_factory.settings.name: output_factory
            for output_factory in output_factories
        }
        self._selected = self._output_factory(default).settings
        self._outputs: dict[str, AudioOutput] = {}
        self._active: AudioOutput | None = None
        self._resources = AsyncExitStack()
        self._open_lock = asyncio.Lock()

    async def __aenter__(self) -> Self:
        self._active = await self._open(self._selected.name)
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self._active = None
        self._outputs.clear()
        await self._resources.aclose()

    @property
    def options(self) -> tuple[AudioOutputSettings, ...]:
        return tuple(
            output_factory.settings
            for output_factory in self._output_factories.values()
        )

    @property
    def selected(self) -> AudioOutputSettings:
        return self._selected

    async def select(self, name: str) -> AudioOutputSettings:
        """Play through the output called ``name`` from the next playback on.

        Raises ``KeyError`` for an unlisted name and whatever the output raises
        when it cannot be opened; the selection stays unchanged in both cases.
        """
        await self._open(name)
        self._selected = self._output_factory(name).settings
        return self._selected

    async def volume_control(self, name: str) -> VolumeControl | None:
        """Open the output called ``name`` and return its volume, if it has one."""
        output = await self._open(name)
        if isinstance(output, VolumeControl):
            return output
        return None

    @property
    def is_playing(self) -> bool:
        return self._current.is_playing

    def duck_while_listening(self) -> AbstractAsyncContextManager[None]:
        return self._outputs[self._selected.name].duck_while_listening()

    async def wait_for_playout(self) -> None:
        await self._current.wait_for_playout()

    async def start(self, *, sample_rate: int, channels: int) -> None:
        selected = self._outputs[self._selected.name]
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
    def _current(self) -> AudioOutput:
        if self._active is None:
            raise RuntimeError("Audio output is not open.")
        return self._active

    def _output_factory(self, name: str) -> AudioOutputFactory:
        output_factory = self._output_factories.get(name)
        if output_factory is None:
            raise KeyError(name)
        return output_factory

    async def _open(self, name: str) -> AudioOutput:
        output_factory = self._output_factory(name)
        async with self._open_lock:
            output = self._outputs.get(name)
            if output is not None:
                return output
            # A failed open releases what it acquired, so a retry starts clean.
            async with AsyncExitStack() as resources:
                output = await output_factory.open(resources)
                opened = resources.pop_all()
            self._resources.push_async_callback(opened.aclose)
            self._outputs[name] = output
            return output


async def _stop_previous(output: AudioOutput) -> None:
    try:
        await output.stop()
    except Exception:
        logger.exception("Could not stop the previous audio output.")
