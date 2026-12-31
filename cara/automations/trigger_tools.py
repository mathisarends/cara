from typing import Annotated

from harnessed import Plugin, needs, tool
from harnessed.tools import ToolError
from pydantic import Field

from .alarms import clock_time
from .models import Automation, RoomEntry
from .room_triggers import RoomTriggers
from .tool_arguments import destination_room

_DEFAULT_COOLDOWN_MINUTES = 30.0
_INSTRUCTIONS = (
    "Use when_room_entered when the user wants something to happen when they "
    "next come into a room, or whenever someone does. Sensors watch these "
    "rooms: {rooms}. They cannot tell people apart, so when you accept such a "
    "request, say briefly that anyone entering sets it off. Do not put private "
    "details, such as messages or health data, into one unless the user insists "
    "after hearing that. Sensors notice people entering, not leaving."
)


class RoomTriggerTools(Plugin):
    _room_triggers = needs(RoomTriggers)

    def __init__(self, sensed_rooms: tuple[str, ...]) -> None:
        super().__init__()
        self._sensed_rooms = sensed_rooms

    def instructions(self) -> str:
        return _INSTRUCTIONS.format(rooms=", ".join(self._sensed_rooms))

    @tool(
        description=(
            "Carry out instruction when someone enters the empty room room_id.\n\n"
            "instruction is what to remind the user of or what to do, complete "
            "enough to follow hours later without this conversation. It fires "
            'once, for "when I am next in the kitchen"; with repeat it fires '
            'whenever someone enters, for "whenever", at most once per '
            "cooldown_minutes (default 30). starts_at and ends_at limit it to "
            "local times of day such as 06:00 and 11:00. For the first time each "
            "morning, use repeat with such a window and a cooldown as long as the "
            "window. You are heard in the room entered, or in the current room if "
            "that one has no speaker. Someone already in the room has to leave "
            "and come back. Cancel it with cancel_automation."
        )
    )
    async def when_room_entered(
        self,
        instruction: str,
        room_id: str,
        *,
        repeat: bool = False,
        cooldown_minutes: Annotated[float, Field(gt=0)] | None = None,
        starts_at: str | None = None,
        ends_at: str | None = None,
    ) -> Automation:
        if not instruction.strip():
            raise ToolError("A trigger needs an instruction")
        if room_id not in self._sensed_rooms:
            known = ", ".join(self._sensed_rooms)
            raise ToolError(f"No sensor watches room {room_id!r}; watched: {known}")
        if cooldown_minutes is not None and not repeat:
            raise ToolError("Only a repeating trigger has a cooldown")
        if repeat and cooldown_minutes is None:
            cooldown_minutes = _DEFAULT_COOLDOWN_MINUTES
        try:
            room_entry = RoomEntry(
                room_id=room_id,
                starts_at=None if starts_at is None else clock_time(starts_at),
                ends_at=None if ends_at is None else clock_time(ends_at),
                cooldown_minutes=cooldown_minutes,
            )
            asked_in = destination_room(None, None)
            return await self._room_triggers.add(
                instruction, room_entry, asked_in=asked_in
            )
        except ValueError as error:
            raise ToolError(str(error)) from error
