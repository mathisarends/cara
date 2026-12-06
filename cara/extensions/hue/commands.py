from typing import Annotated
from uuid import UUID

from harnessed import Plugin, hook
from hueify import Hueify
from pydantic import BaseModel, ConfigDict, Field

from cara.commands import CollectCommands, Command, CommandResult, NoArguments
from cara.situation import VOICE_ORIGIN, RoomRouting

from .actions import check_response, select_resource


class HueCommands(Plugin):
    """Offer switching and dimming the lights as direct commands.

    They act on the Hue room of the room the user speaks from. A room without
    one, or a request from no room, fails the command, so the model answers.
    """

    def __init__(self, room_routing: RoomRouting | None) -> None:
        super().__init__()
        self._room_routing = room_routing

    @hook(CollectCommands)
    def _register(self, event: CollectCommands) -> None:
        commands = (
            Command(
                "light.on", "Switch on the lights here.", NoArguments, self._turn_on
            ),
            Command(
                "light.off", "Switch off the lights here.", NoArguments, self._turn_off
            ),
            Command(
                "light.change",
                "Make the lights here brighter or dimmer by some percentage points.",
                _BrightnessChange,
                self._change_brightness,
            ),
            Command(
                "light.set",
                "Set the brightness of the lights here to a percentage.",
                _BrightnessLevel,
                self._set_brightness,
            ),
        )
        for command in commands:
            event.add(command)

    async def _turn_on(self, arguments: NoArguments) -> CommandResult:
        name = self._target_room()
        async with Hueify() as hue_bridge:
            room_id = await _room_id(hue_bridge, name)
            response = await hue_bridge.rooms.turn_on(room_id)
        check_response(response)
        return CommandResult(f"Switched on the lights in {name}.", {"room": name})

    async def _turn_off(self, arguments: NoArguments) -> CommandResult:
        name = self._target_room()
        async with Hueify() as hue_bridge:
            room_id = await _room_id(hue_bridge, name)
            response = await hue_bridge.rooms.turn_off(room_id)
        check_response(response)
        return CommandResult(f"Switched off the lights in {name}.", {"room": name})

    async def _change_brightness(self, arguments: "_BrightnessChange") -> CommandResult:
        name = self._target_room()
        change = arguments.change
        async with Hueify() as hue_bridge:
            room_id = await _room_id(hue_bridge, name)
            grouped_light = await hue_bridge.rooms.grouped_light(room_id)
            before = grouped_light.brightness
            if before is None:
                raise LookupError(f"The lights in {name} cannot be dimmed")
            if not grouped_light.is_on:
                if change < 0:
                    raise LookupError(f"The lights in {name} are off")
                # A dark room counts as zero, so brighter switches on that far.
                brightness = change
                response = await hue_bridge.rooms.set_brightness(room_id, brightness)
            else:
                # Each lamp moves by the change, keeping their differences;
                # the room's mean says how bright it is afterwards.
                brightness = _clamp_brightness(round(before) + change)
                if change > 0:
                    response = await hue_bridge.rooms.brighten(room_id, by=change)
                else:
                    response = await hue_bridge.rooms.dim(room_id, by=-change)
        check_response(response)
        return CommandResult(
            f"Changed the lights in {name} by {change} percentage points to about "
            f"{brightness} percent.",
            {"room": name, "change": change, "brightness": brightness},
        )

    async def _set_brightness(self, arguments: "_BrightnessLevel") -> CommandResult:
        name = self._target_room()
        async with Hueify() as hue_bridge:
            room_id = await _room_id(hue_bridge, name)
            response = await hue_bridge.rooms.set_brightness(
                room_id, arguments.brightness
            )
        check_response(response)
        return CommandResult(
            f"Set the lights in {name} to {arguments.brightness} percent.",
            {"room": name, "brightness": arguments.brightness},
        )

    def _target_room(self) -> str:
        origin = VOICE_ORIGIN.get()
        if self._room_routing is None or origin is None:
            raise LookupError("The request comes from no room with Hue lights")
        hue_room = self._room_routing.hue_room(origin.room_id)
        if hue_room is None:
            raise LookupError(f"The room {origin.room_id!r} names no Hue room")
        return hue_room


def _clamp_brightness(brightness: int) -> int:
    # Dimming stops at the lamps' lowest level and leaves them on.
    return max(1, min(100, brightness))


async def _room_id(hue_bridge: Hueify, name: str) -> UUID:
    # An exact name: a fuzzy match could switch the lights of another room.
    rooms = await hue_bridge.rooms.list()
    check_response(rooms)
    room = select_resource(rooms.data, name)
    return room.id


class _BrightnessChange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Percentage points to brighten the lights by, or to dim them by when negative.
    change: Annotated[int, Field(ge=-100, le=100)]


class _BrightnessLevel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Zero is no brightness but switching off, which light.off says as such.
    brightness: Annotated[int, Field(ge=1, le=100)]
