from contextlib import AsyncExitStack

from sonosify import SonosClient

from cara.audio.devices import AudioDeviceFactory, AudioDevices
from cara.audio.input import MicrophoneAudioInput
from cara.audio.plugin import Devices
from cara.sonos.output import SonosOutput
from cara.sonos.settings import SonosSettings


class SonosDevices(Devices):
    def __init__(self, settings: SonosSettings) -> None:
        device_factory = _SonosDeviceFactory(settings)
        super().__init__(device_factory)


class _SonosDeviceFactory(AudioDeviceFactory):
    def __init__(self, settings: SonosSettings) -> None:
        self._settings = settings

    async def open(self, resources: AsyncExitStack) -> AudioDevices:
        sonos_client = SonosClient(self._settings.ip_address)
        await resources.enter_async_context(sonos_client)
        microphone = MicrophoneAudioInput()
        speaker = SonosOutput(client=sonos_client, settings=self._settings)
        return AudioDevices(microphone, speaker)
