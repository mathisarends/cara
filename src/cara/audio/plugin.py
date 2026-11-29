from contextlib import AsyncExitStack

from harnessed.kernel import PluginBase, Scope, needs, observes

from cara.audio.buffered_input import BufferedAudioInput
from cara.audio.devices import AudioDeviceFactory, AudioDeviceProcessor, AudioDevices
from cara.audio.input import MicrophoneAudioInput
from cara.audio.output import LocalAudioOutput
from cara.audio.ports import AudioOutput
from cara.audio.session import PortAudioSession


class LocalDevices(AudioDeviceFactory):
    async def open(self, resources: AsyncExitStack) -> AudioDevices:
        port_audio = PortAudioSession()
        session = resources.enter_context(port_audio)
        microphone = MicrophoneAudioInput(session=session)
        speaker = LocalAudioOutput(session=session)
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
    _audio_devices = needs(AudioDevices)
    _audio_device_processor = observes(AudioDeviceProcessor)

    async def setup(self, scope: Scope) -> None:
        devices = self._audio_devices
        processor = self._audio_device_processor
        if processor is not None:
            devices = processor.process(devices)
        buffered = BufferedAudioInput(devices.input, echo_presence=devices.echo_presence)
        scope.provide(BufferedAudioInput, buffered)
        scope.provide(AudioOutput, devices.output)
