from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager

from harnessed import Plugin, PluginScope, needs, observes, tool
from harnessed.tools import ToolError
from pydantic import BaseModel

from cara.situation import VOICE_ORIGIN

from .buffered_input import BufferedAudioInput
from .devices import (
    AUDIO_DEVICE_TRANSFORM,
    MICROPHONE_BUFFERS,
    AudioDevices,
    NamedMicrophone,
)
from .outputs import SwitchableOutput
from .ports import AudioInput, AudioOutput, EchoPresence
from .settings import AudioOutputSettings
from .volume import VolumeControl, clamp_volume

_INSTRUCTIONS = (
    "You speak through one of several audio outputs, such as this computer's "
    "speaker or a network speaker. Use list_audio_outputs to see them and "
    "switch_audio_output when the user asks you to speak through another one. "
    "The switch applies to the next audio you start playing. Configured rooms "
    "route each new spoken turn to its microphone's speech output. Without rooms "
    "a switch lasts until restart. Use get_output_volume and "
    "set_output_volume when the user "
    "asks you to be louder or quieter or to change an output's volume. "
    "An output or microphone on the system default follows the device that "
    "other applications use, such as headphones the user just put on; device "
    "names the hardware in use now."
)


class Devices(Plugin):
    def __init__(
        self,
        microphones: Mapping[str, AudioInput],
        speech_output: AbstractAsyncContextManager[AudioOutput],
    ) -> None:
        super().__init__()
        if not microphones:
            raise ValueError("Cara needs at least one microphone")
        self._microphones = microphones
        self._speech_output = speech_output

    async def setup(self, scope: PluginScope) -> None:
        primary, *others = (
            _named(name, microphone) for name, microphone in self._microphones.items()
        )
        output = await scope.enter(self._speech_output)
        devices = AudioDevices(
            primary.input,
            output,
            echo_presence=primary.echo_presence,
            microphone_name=primary.name,
            additional_microphones=tuple(others),
        )
        scope.provide(AudioDevices, devices)


class BufferedAudio(Plugin):
    _audio_devices = needs(AudioDevices)
    _audio_device_transform = observes(AUDIO_DEVICE_TRANSFORM)

    async def setup(self, scope: PluginScope) -> None:
        devices = self._audio_devices
        transform = self._audio_device_transform
        if transform is not None:
            devices = transform(devices)
        buffered = BufferedAudioInput(
            devices.input, echo_presence=devices.echo_presence
        )
        scope.provide(BufferedAudioInput, buffered)
        microphones = {devices.microphone_name: buffered}
        for microphone in devices.additional_microphones:
            microphones[microphone.name] = BufferedAudioInput(
                microphone.input, echo_presence=microphone.echo_presence
            )
        scope.provide(MICROPHONE_BUFFERS, microphones)
        scope.provide(AudioOutput, devices.output)


class AudioOutputChoice(BaseModel):
    name: str
    description: str
    selected: bool
    device: str | None


class Microphone(BaseModel):
    name: str
    device: str | None


class OutputVolume(BaseModel):
    output: str
    volume: int


class OutputSwitching(Plugin):
    def __init__(
        self,
        switchable_output: SwitchableOutput,
        microphones: Mapping[str, AudioInput],
        *,
        room_routing_enabled: bool = False,
    ) -> None:
        super().__init__()
        self._microphones = microphones
        self._switchable_output = switchable_output
        self._room_routing_enabled = room_routing_enabled

    def instructions(self) -> str:
        return _INSTRUCTIONS

    @tool(
        description="List the audio outputs you can speak through, the hardware "
        "each one uses now, and mark the current one.",
        readonly=True,
    )
    async def list_audio_outputs(self) -> list[AudioOutputChoice]:
        return [
            await self._choice(option) for option in self._switchable_output.options
        ]

    @tool(
        description="List the microphones you hear through and the hardware each "
        "one uses now.",
        readonly=True,
    )
    async def list_microphones(self) -> list[Microphone]:
        return [
            Microphone(name=name, device=await microphone.device_name())
            for name, microphone in self._microphones.items()
        ]

    @tool(
        description="Speak through the output called name, as list_audio_outputs shows."
    )
    async def switch_audio_output(self, name: str) -> AudioOutputChoice:
        if self._room_routing_enabled and VOICE_ORIGIN.get() is None:
            raise ToolError("A background turn can send speech with announce_in_room")
        try:
            option = await self._switchable_output.select(name)
        except KeyError as error:
            raise ToolError(
                f"No audio output is called {name}; use list_audio_outputs"
            ) from error
        except Exception as error:
            raise ToolError(f"Cannot switch to {name}: {error}") from error
        return await self._choice(option)

    @tool(
        description="Read the volume of the output called name, by default the "
        "current one.",
        readonly=True,
    )
    async def get_output_volume(self, name: str | None = None) -> OutputVolume:
        name, volume_control = await self._volume_control(name)
        volume = await volume_control.get_volume()
        return OutputVolume(output=name, volume=volume)

    @tool(
        description=(
            "Set the volume of the output called name, by default the current one.\n\n"
            "Give volume in percent from 0 to 100, or change to raise or lower the "
            "current volume by that many percentage points, such as 10 or -10."
        )
    )
    async def set_output_volume(
        self,
        volume: int | None = None,
        change: int | None = None,
        name: str | None = None,
    ) -> OutputVolume:
        if volume is not None and change is not None:
            raise ToolError("Give either a volume or a change, not both")
        name, volume_control = await self._volume_control(name)
        if volume is None:
            if change is None:
                raise ToolError("Give a volume or a change")
            volume = await volume_control.get_volume() + change
        target = clamp_volume(volume)
        await volume_control.set_volume(target)
        return OutputVolume(output=name, volume=target)

    async def _volume_control(self, name: str | None) -> tuple[str, VolumeControl]:
        if name is None:
            name = self._switchable_output.selected.name
        try:
            volume_control = await self._switchable_output.volume_control(name)
        except KeyError as error:
            raise ToolError(
                f"No audio output is called {name}; use list_audio_outputs"
            ) from error
        except Exception as error:
            raise ToolError(f"Cannot open {name}: {error}") from error
        if volume_control is None:
            raise ToolError(f"{name} has no volume control")
        return name, volume_control

    async def _choice(self, option: AudioOutputSettings) -> AudioOutputChoice:
        selected = option.name == self._switchable_output.selected.name
        device = await self._switchable_output.device_name_of(option.name)
        return AudioOutputChoice(
            name=option.name,
            description=option.description,
            selected=selected,
            device=device,
        )


def _named(name: str, microphone: AudioInput) -> NamedMicrophone:
    echo_presence = microphone if isinstance(microphone, EchoPresence) else None
    return NamedMicrophone(name, microphone, echo_presence)
