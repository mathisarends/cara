from datetime import datetime, timedelta

from harnessed.tools import ToolError

from cara.situation import VOICE_ORIGIN, RoomRouting


def destination_room(
    room_routing: RoomRouting | None, room_id: str | None
) -> str | None:
    origin = VOICE_ORIGIN.get()
    if room_id is None:
        return origin.room_id if origin is not None else None
    if room_routing is None:
        raise ToolError("No rooms are configured")
    try:
        room_routing.speech_output(room_id)
    except ValueError as error:
        raise ToolError(str(error)) from error
    return room_id


def resolve_time(
    in_minutes: float | None,
    at: str | None,
    *,
    parameters: str = "in_minutes and at",
) -> datetime:
    now = datetime.now().astimezone()
    match in_minutes, at:
        case float() | int() as minutes, None:
            return now + timedelta(minutes=minutes)
        case None, str() as moment:
            try:
                due_at = datetime.fromisoformat(moment).astimezone()
            except ValueError as error:
                raise ToolError(
                    f"{moment!r} is not an ISO 8601 date and time"
                ) from error
            if due_at <= now:
                raise ToolError(f"{due_at.isoformat()} has already passed")
            return due_at
        case _:
            raise ToolError(f"Give exactly one of {parameters}")
