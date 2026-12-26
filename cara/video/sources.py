from collections.abc import AsyncGenerator, Callable, Collection, Mapping
from dataclasses import dataclass

import numpy as np

from cara.devices import DeviceDirectory
from cara.situation import RoomId, RoomSettings


@dataclass(frozen=True, slots=True)
class VideoSource[Frame]:
    frames: Callable[[], AsyncGenerator[Frame]]
    description: str = ""


class LiveCameras(DeviceDirectory[VideoSource[np.ndarray] | VideoSource[bytes]]):
    def __init__(self, rooms: Mapping[RoomId, RoomSettings]) -> None:
        super().__init__()
        self._rooms = rooms

    def preferred(
        self, room_id: RoomId | None, available: Collection[str]
    ) -> str | None:
        room = self._rooms.get(room_id) if room_id is not None else None
        if room is not None and room.cameras:
            if len(room.cameras) == 1:
                return room.cameras[0]
            return room.default_camera
        if any(room.cameras for room in self._rooms.values()):
            return None
        return next(iter(available)) if len(available) == 1 else None
