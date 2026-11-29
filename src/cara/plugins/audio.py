from contextlib import AsyncExitStack

from harnessed.kernel import PluginBase, Scope, needs
from sonosify import SonosClient

from cara.audio import (
    AudioDeviceFactory,
    AudioDevices,
    AudioOutput,
    BufferedAudioInput,
    PortAudioSession,
)
from cara.audio.input import MicrophoneAudioInput
from cara.audio.output import LocalAudioOutput
from cara.audio.output.sonos import SonosOutput
from cara.echo_cancellation import EchoCancellationSettings, wrap_with_echo_cancellation
from cara.sonos import SonosSettings


class LocalDevices(AudioDeviceFactory):
    async def open(self, resources: AsyncExitStack) -> AudioDevices:
        port_audio = PortAudioSession()
        session = resources.enter_context(port_audio)
        microphone = MicrophoneAudioInput(session=session)
        speaker = LocalAudioOutput(session=session)
        return AudioDevices(microphone, speaker)


class SonosDevices(AudioDeviceFactory):
    def __init__(self, settings: SonosSettings) -> None:
        self._settings = settings

    async def open(self, resources: AsyncExitStack) -> AudioDevices:
        sonos_client = SonosClient(self._settings.ip_address)
        await resources.enter_async_context(sonos_client)
        microphone = MicrophoneAudioInput()
        speaker = SonosOutput(client=sonos_client, settings=self._settings)
        return AudioDevices(microphone, speaker)


class Devices(PluginBase):
    def __init__(self, device_factory: AudioDeviceFactory) -> None:
        super().__init__()
        self._device_factory = device_factory

    async def setup(self, scope: Scope) -> None:
        resources = AsyncExitStack()
        await scope.enter(resources)
        devices = await self._device_factory.open(resources)
        scope.provide(AudioDevices, devices)


class BufferedAudio(PluginBase):
    _devices = needs(AudioDevices)

    def __init__(self, echo_cancellation: EchoCancellationSettings | None) -> None:
        super().__init__()
        self._echo_cancellation = echo_cancellation

    async def setup(self, scope: Scope) -> None:
        microphone, speaker = self._devices.input, self._devices.output
        if self._echo_cancellation is None:
            buffered = BufferedAudioInput(microphone)
        else:
            microphone, speaker, echo = wrap_with_echo_cancellation(
                microphone, speaker, settings=self._echo_cancellation
            )
            buffered = BufferedAudioInput(microphone, echo_presence=echo)
        scope.provide(BufferedAudioInput, buffered)
        scope.provide(AudioOutput, speaker)
