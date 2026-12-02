from abc import ABC, abstractmethod
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass

from harnessed.kernel import Key

from cara.core.audio.ports import AudioInput, AudioOutput, EchoPresence


@dataclass(frozen=True, slots=True)
class AudioDevices:
    input: AudioInput
    output: AudioOutput
    echo_presence: EchoPresence | None = None


AUDIO_DEVICE_TRANSFORM = Key[Callable[[AudioDevices], AudioDevices]](
    "cara.core.audio.device_transform"
)


class AudioDeviceFactory(ABC):
    @abstractmethod
    async def open(self, resources: AsyncExitStack) -> AudioDevices:
        """Open the devices, registering whatever must be closed on ``resources``."""
