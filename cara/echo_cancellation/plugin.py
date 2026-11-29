from harnessed.kernel import PluginBase

from cara.audio.devices import AudioDeviceProcessor, AudioDevices
from cara.echo_cancellation.models import EchoCancellationSettings
from cara.echo_cancellation.pipeline import wrap_with_echo_cancellation


class EchoCancellation(PluginBase, AudioDeviceProcessor, provides=AudioDeviceProcessor):
    def __init__(self, settings: EchoCancellationSettings) -> None:
        super().__init__()
        self._settings = settings

    def process(self, devices: AudioDevices) -> AudioDevices:
        microphone, speaker, echo_presence = wrap_with_echo_cancellation(
            devices.input, devices.output, settings=self._settings
        )
        return AudioDevices(microphone, speaker, echo_presence)
