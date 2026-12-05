from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass

from harnessed.kernel import Key

from .buffered_input import BufferedAudioInput
from .outputs import SwitchableOutput
from .ports import AudioInput, AudioOutput, EchoPresence


@dataclass(frozen=True, slots=True)
class NamedMicrophone:
    name: str
    input: AudioInput
    echo_presence: EchoPresence | None = None


@dataclass(frozen=True, slots=True)
class AudioDevices:
    input: AudioInput
    output: AudioOutput
    echo_presence: EchoPresence | None = None
    microphone_name: str = "local"
    additional_microphones: tuple[NamedMicrophone, ...] = ()


AUDIO_DEVICE_TRANSFORM = Key[Callable[[AudioDevices], AudioDevices]](
    "cara.audio.device_transform"
)
MICROPHONE_BUFFERS = Key[dict[str, BufferedAudioInput]]("cara.audio.microphones")


class AudioDeviceFactory(ABC):
    @abstractmethod
    async def open(self, resources: AsyncExitStack) -> AudioDevices:
        """Open the devices, registering whatever must be closed on ``resources``."""


class AudioInputFactory(ABC):
    @abstractmethod
    async def open(self, resources: AsyncExitStack) -> AudioInput:
        """Open the input, registering whatever must be closed on ``resources``."""


class SwitchableOutputDevices(AudioDeviceFactory):
    """Open configured microphones alongside the shared speech outputs."""

    def __init__(
        self,
        microphone_factories: Mapping[str, AudioInputFactory],
        switchable_output: SwitchableOutput,
    ) -> None:
        self._microphone_factories = microphone_factories
        self._switchable_output = switchable_output

    async def open(self, resources: AsyncExitStack) -> AudioDevices:
        microphones = []
        for name, factory in self._microphone_factories.items():
            microphone = await factory.open(resources)
            # A microphone that reports its own echo had it cancelled where
            # it was captured, as on a node with a speaker of its own.
            echo_presence = microphone if isinstance(microphone, EchoPresence) else None
            device = NamedMicrophone(name, microphone, echo_presence)
            microphones.append(device)
        primary, *others = microphones
        await resources.enter_async_context(self._switchable_output)
        return AudioDevices(
            primary.input,
            self._switchable_output,
            echo_presence=primary.echo_presence,
            microphone_name=primary.name,
            additional_microphones=tuple(others),
        )
