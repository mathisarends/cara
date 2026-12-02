from abc import ABC, abstractmethod
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass

from harnessed.kernel import Key

from cara.audio.outputs import SwitchableOutput
from cara.audio.ports import AudioInput, AudioOutput, EchoPresence


@dataclass(frozen=True, slots=True)
class AudioDevices:
    input: AudioInput
    output: AudioOutput
    echo_presence: EchoPresence | None = None


AUDIO_DEVICE_TRANSFORM = Key[Callable[[AudioDevices], AudioDevices]](
    "cara.audio.device_transform"
)


class AudioDeviceFactory(ABC):
    @abstractmethod
    async def open(self, resources: AsyncExitStack) -> AudioDevices:
        """Open the devices, registering whatever must be closed on ``resources``."""


class AudioInputFactory(ABC):
    @abstractmethod
    async def open(self, resources: AsyncExitStack) -> AudioInput:
        """Open the input, registering whatever must be closed on ``resources``."""


class SwitchableOutputDevices(AudioDeviceFactory):
    """Pairs one microphone with the outputs Cara can switch between."""

    def __init__(
        self,
        microphone_factory: AudioInputFactory,
        switchable_output: SwitchableOutput,
    ) -> None:
        self._microphone_factory = microphone_factory
        self._switchable_output = switchable_output

    async def open(self, resources: AsyncExitStack) -> AudioDevices:
        microphone = await self._microphone_factory.open(resources)
        await resources.enter_async_context(self._switchable_output)
        return AudioDevices(microphone, self._switchable_output)
