from contextlib import AsyncExitStack

from cara.audio import AudioInput, AudioInputFactory, AudioOutput, AudioOutputFactory

from .input import MicrophoneAudioInput
from .output import LocalAudioOutput
from .session import PortAudioSession
from .settings import LocalOutputSettings


class LocalMicrophone(AudioInputFactory):
    def __init__(self, device_index: int | None = None) -> None:
        self._device_index = device_index

    async def open(self, resources: AsyncExitStack) -> AudioInput:
        port_audio = PortAudioSession()
        session = resources.enter_context(port_audio)
        return MicrophoneAudioInput(session=session, device_index=self._device_index)


class LocalOutputFactory(AudioOutputFactory):
    def __init__(self, settings: LocalOutputSettings) -> None:
        self._settings = settings

    @property
    def settings(self) -> LocalOutputSettings:
        return self._settings

    async def open(self, resources: AsyncExitStack) -> AudioOutput:
        port_audio = PortAudioSession()
        session = resources.enter_context(port_audio)
        return LocalAudioOutput(
            session=session, device_index=self._settings.device_index
        )
