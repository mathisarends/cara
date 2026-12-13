from collections.abc import Callable
from dataclasses import dataclass

from harnessed.kernel import Key

from .buffered_input import BufferedAudioInput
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
