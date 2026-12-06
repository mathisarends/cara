from typing import Annotated

from harnessed import Plugin, hook
from pydantic import BaseModel, ConfigDict, Field

from cara.commands import CollectCommands, Command, CommandResult, NoArguments
from cara.situation import VOICE_ORIGIN, RoomRouting

from .music import MusicControl
from .outputs import SwitchableOutput
from .volume import VolumeControl, clamp_volume


class OutputCommands(Plugin):
    """Offer volume and music control as direct commands.

    They act on the output that plays music in the room the user speaks from
    and, where the room names none, on the output Cara speaks through. An
    output that lacks the capability fails the command, so the model answers.
    """

    def __init__(
        self,
        switchable_output: SwitchableOutput,
        *,
        room_routing: RoomRouting | None = None,
    ) -> None:
        super().__init__()
        self._switchable_output = switchable_output
        self._room_routing = room_routing

    @hook(CollectCommands)
    def _register(self, event: CollectCommands) -> None:
        commands = (
            Command(
                "volume.change",
                "Raise or lower the volume by some percentage points.",
                _VolumeChange,
                self._change_volume,
            ),
            Command(
                "volume.set",
                "Set the volume to a percentage.",
                _VolumeLevel,
                self._set_volume,
            ),
            Command("music.pause", "Pause the music.", NoArguments, self._pause_music),
            Command(
                "music.resume",
                "Continue the paused music.",
                NoArguments,
                self._resume_music,
            ),
            Command(
                "music.next", "Skip to the next track.", NoArguments, self._next_track
            ),
            Command(
                "music.previous",
                "Go back to the previous track.",
                NoArguments,
                self._previous_track,
            ),
        )
        for command in commands:
            event.add(command)

    async def _change_volume(self, arguments: "_VolumeChange") -> CommandResult:
        name = self._target_output()
        volume_control = await self._volume_control(name)
        before = await volume_control.get_volume()
        volume = clamp_volume(before + arguments.change)
        await volume_control.set_volume(volume)
        return CommandResult(
            f"Changed the volume of {name} from {before} to {volume} percent.",
            {"output": name, "volume": volume},
        )

    async def _set_volume(self, arguments: "_VolumeLevel") -> CommandResult:
        name = self._target_output()
        volume_control = await self._volume_control(name)
        await volume_control.set_volume(arguments.volume)
        return CommandResult(
            f"Set the volume of {name} to {arguments.volume} percent.",
            {"output": name, "volume": arguments.volume},
        )

    async def _pause_music(self, arguments: NoArguments) -> CommandResult:
        name = self._target_output()
        music_control = await self._music_control(name)
        await music_control.pause_music()
        return CommandResult(f"Paused the music on {name}.", {"output": name})

    async def _resume_music(self, arguments: NoArguments) -> CommandResult:
        name = self._target_output()
        music_control = await self._music_control(name)
        await music_control.resume_music()
        return CommandResult(f"Continued the music on {name}.", {"output": name})

    async def _next_track(self, arguments: NoArguments) -> CommandResult:
        name = self._target_output()
        music_control = await self._music_control(name)
        await music_control.next_track()
        return CommandResult(f"Skipped to the next track on {name}.", {"output": name})

    async def _previous_track(self, arguments: NoArguments) -> CommandResult:
        name = self._target_output()
        music_control = await self._music_control(name)
        await music_control.previous_track()
        return CommandResult(
            f"Went back to the previous track on {name}.", {"output": name}
        )

    def _target_output(self) -> str:
        origin = VOICE_ORIGIN.get()
        if self._room_routing is not None and origin is not None:
            music_output = self._room_routing.music_output(origin.room_id)
            if music_output is not None:
                return music_output
        return self._switchable_output.selected.name

    async def _volume_control(self, name: str) -> VolumeControl:
        volume_control = await self._switchable_output.volume_control(name)
        if volume_control is None:
            raise LookupError(f"{name} has no volume control")
        return volume_control

    async def _music_control(self, name: str) -> MusicControl:
        music_control = await self._switchable_output.music_control(name)
        if music_control is None:
            raise LookupError(f"{name} cannot steer music")
        return music_control


class _VolumeChange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Percentage points to raise the volume by, or to lower it by when negative.
    change: Annotated[int, Field(ge=-100, le=100)]


class _VolumeLevel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    volume: Annotated[int, Field(ge=0, le=100)]
