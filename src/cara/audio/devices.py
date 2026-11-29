from abc import ABC, abstractmethod
from contextlib import AsyncExitStack
from dataclasses import dataclass

from cara.audio.ports import AudioInput, AudioOutput, EchoPresence


@dataclass(frozen=True, slots=True)
class AudioDevices:
    input: AudioInput
    output: AudioOutput
    echo_presence: EchoPresence | None = None


class AudioDeviceFactory(ABC):
    @abstractmethod
    async def open(self, resources: AsyncExitStack) -> AudioDevices:
        """Open the devices, registering whatever must be closed on ``resources``."""


class AudioDeviceProcessor(ABC):
    @abstractmethod
    def process(self, devices: AudioDevices) -> AudioDevices:
        """Apply processing to the devices before microphone capture starts."""
