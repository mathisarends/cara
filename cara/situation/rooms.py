import json
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

type RoomId = str
type RoomLabel = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


@dataclass(frozen=True, slots=True)
class VoiceOrigin:
    room_id: str
    speaker: str | None = None

    @property
    def thread_scope(self) -> str:
        if self.speaker is not None:
            return f"speaker:{self.speaker}"
        return f"room:{self.room_id}"


VOICE_ORIGIN = ContextVar[VoiceOrigin | None]("cara.voice_origin", default=None)


class _RoomSensor(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    device: RoomLabel
    area: RoomLabel | None = None

    @model_validator(mode="before")
    @classmethod
    def _device_shorthand(cls, value: object) -> object:
        return {"device": value} if isinstance(value, str) else value


class _RoomSensors(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    motion: tuple[_RoomSensor, ...] = ()
    presence: tuple[_RoomSensor, ...] = ()

    @field_validator("motion", "presence", mode="before")
    @classmethod
    def _single_sensor(cls, value: object) -> object:
        return (value,) if isinstance(value, str | dict | _RoomSensor) else value


class RoomSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: RoomLabel
    microphones: tuple[RoomLabel, ...] = ()
    cameras: tuple[RoomLabel, ...] = ()
    default_camera: RoomLabel | None = None
    speech_output: RoomLabel | None = None
    music_output: RoomLabel | None = None
    hue_room: RoomLabel | None = None
    hue_area: RoomLabel | None = None
    sensors: _RoomSensors = Field(default_factory=_RoomSensors)


class RoomRouting:
    def __init__(
        self,
        rooms: Mapping[RoomId, RoomSettings],
        *,
        default_output: str,
        select_output: Callable[[str, str | None], Awaitable[object]],
        move_output: Callable[[str, str | None], Awaitable[object]] | None = None,
    ) -> None:
        self._rooms = rooms
        self._select_output = select_output
        self._move_output = move_output if move_output is not None else select_output
        self._default_output = default_output
        self._origins = _microphone_rooms(rooms)

    async def accept_microphone(self, microphone: str) -> str:
        room_id = self._origins[microphone]
        await self.select_room(room_id)
        return room_id

    async def select_room(self, room_id: str | None) -> tuple[str, ...]:
        if room_id is None:
            await self._select_output(self._default_output, None)
            return ()
        output = self.speech_output(room_id)
        room = self._rooms[room_id]
        await self._select_output(output, room.music_output)
        return room.microphones

    async def follow(self, room_id: str) -> tuple[str, ...] | None:
        room = self._rooms.get(room_id)
        if room is None or room.speech_output is None:
            return None
        await self._move_output(room.speech_output, room.music_output)
        return room.microphones

    def speech_output(self, room_id: str) -> str:
        room = self._rooms.get(room_id)
        if room is None:
            raise ValueError(f"Unknown room {room_id!r}")
        output = room.speech_output
        if output is None:
            raise ValueError(f"No speech output for room {room_id!r}")
        return output

    def instructions(self, music_devices: Mapping[str, str]) -> str:
        rooms = {
            key: room.model_dump(exclude_none=True, exclude={"sensors"})
            for key, room in self._rooms.items()
        }
        return (
            "Use the configured room directory for device routing. Each spoken turn "
            "identifies its source room. An explicit room wins; 'here' always means "
            "the source room. A follow-up about a previous device keeps that target. "
            "For a new request use the source room. Use hue_room for room lighting "
            "and music_output for music. Address a Sonos music output by its "
            "configured IP. Ask if a destination or capability is "
            "missing or ambiguous. These mappings take precedence over TOOLS.md. "
            "Changing lights or music leaves speech in the source room. For a "
            "one-off announcement use announce_in_room with the requested text. Use "
            "switch_audio_output only for explicit requests to speak elsewhere; "
            "the next spoken user turn returns to its microphone's room. "
            f"Rooms: {json.dumps(rooms, ensure_ascii=False)}. "
            f"Music destinations by output: "
            f"{json.dumps(dict(music_devices), ensure_ascii=False)}."
        )


def _microphone_rooms(rooms: Mapping[RoomId, RoomSettings]) -> dict[str, RoomId]:
    origins: dict[str, str] = {}
    for room_id, room in rooms.items():
        for microphone in room.microphones:
            origins[microphone] = room_id
    return origins
