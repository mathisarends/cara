from contextlib import AsyncExitStack

from cara.core.audio.devices import AudioDeviceFactory, AudioDevices
from cara.extensions.local_audio.input import MicrophoneAudioInput
from cara.extensions.local_audio.output import LocalAudioOutput
from cara.extensions.local_audio.session import PortAudioSession


class LocalDevices(AudioDeviceFactory):
    async def open(self, resources: AsyncExitStack) -> AudioDevices:
        port_audio = PortAudioSession()
        session = resources.enter_context(port_audio)
        microphone = MicrophoneAudioInput(session=session)
        speaker = LocalAudioOutput(session=session)
        return AudioDevices(microphone, speaker)
