from contextlib import AsyncExitStack

from sonosify import SonosClient

from cara.core.audio.devices import AudioDeviceFactory, AudioDevices
from cara.extensions.local_audio.input import MicrophoneAudioInput
from cara.extensions.sonos.output import SonosOutput
from cara.extensions.sonos.settings import SonosSettings


class SonosDeviceFactory(AudioDeviceFactory):
    def __init__(self, settings: SonosSettings) -> None:
        self._settings = settings

    async def open(self, resources: AsyncExitStack) -> AudioDevices:
        sonos_client = SonosClient(self._settings.ip_address)
        await resources.enter_async_context(sonos_client)
        microphone = MicrophoneAudioInput()
        speaker = SonosOutput(client=sonos_client, settings=self._settings)
        return AudioDevices(microphone, speaker)
