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
    "a switch lasts until restart. Use get_output_volume and set_output_volume when the user "
    "asks you to be louder or quieter or to change an output's volume."
)


class Devices(Plugin):
    """Provide Cara's microphones and the output she speaks through.

    ``microphones`` maps each microphone's name to its input; a voice session
    starts on the first one. ``speech_output`` stays connected for as long as
    the host runs.
    """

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


class OutputVolume(BaseModel):
    output: str
    # Percent of the output's full volume.
    volume: int


class OutputSwitching(Plugin):
    """Let Cara switch the output she speaks through and change its volume."""

    def __init__(
        self, switchable_output: SwitchableOutput, *, room_routing_enabled: bool = False
    ) -> None:
        super().__init__()
        self._switchable_output = switchable_output
        self._room_routing_enabled = room_routing_enabled

    def instructions(self) -> str:
        return _INSTRUCTIONS

    @tool(
        description="List the audio outputs you can speak through and mark the current one.",
        readonly=True,
    )
    async def list_audio_outputs(self) -> list[AudioOutputChoice]:
        return [self._choice(option) for option in self._switchable_output.options]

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
        # Each output strategy fails in its own way, such as an unreachable speaker.
        except Exception as error:
            raise ToolError(f"Cannot switch to {name}: {error}") from error
        return self._choice(option)

    @tool(
        description="Read the volume of the output called name, by default the current one.",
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
        # Each output strategy fails in its own way, such as an unreachable speaker.
        except Exception as error:
            raise ToolError(f"Cannot open {name}: {error}") from error
        if volume_control is None:
            raise ToolError(f"{name} has no volume control")
        return name, volume_control

    def _choice(self, option: AudioOutputSettings) -> AudioOutputChoice:
        selected = option.name == self._switchable_output.selected.name
        return AudioOutputChoice(
            name=option.name, description=option.description, selected=selected
        )


def _named(name: str, microphone: AudioInput) -> NamedMicrophone:
    # A microphone that reports its own echo had it cancelled where it was
    # captured, as on a node with a speaker of its own.
    echo_presence = microphone if isinstance(microphone, EchoPresence) else None
    return NamedMicrophone(name, microphone, echo_presence)
