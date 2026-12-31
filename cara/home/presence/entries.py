import logging
from collections.abc import Callable, Iterable
from datetime import timedelta
from time import monotonic

from .settings import Detection, Sensor

logger = logging.getLogger(__name__)

_LEAVING_OR_FLICKER_SECONDS = 30


class RoomEntries:
    def __init__(
        self,
        sensors: Iterable[Sensor],
        entered: Callable[[str], object],
        *,
        motion_quiet: timedelta,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._entered = entered
        self._motion_quiet_seconds = motion_quiet.total_seconds()
        self._clock = clock
        self._sensors = tuple(sensors)
        self._readings: dict[Sensor, bool | None] = {}
        self._active_at: dict[str, float] = {}
        self._forget_readings()

    def sensor_changed(self, sensor: Sensor, *, active: bool | None) -> None:
        if active is None:
            self._lost(sensor)
        elif active:
            self._detected(sensor)
        else:
            self.sensor_reported(sensor, active=False)

    def sensor_reported(self, sensor: Sensor, *, active: bool) -> None:
        cleared = not active and self._readings.get(sensor) is True
        outlasts_departure = (
            sensor.detects is Detection.MOTION
            and self._room_readings(sensor.room, Detection.PRESENCE) != []
        )
        if active or (cleared and not outlasts_departure):
            self._active_at[sensor.room] = self._clock()
        self._readings[sensor] = active

    def disconnected(self) -> None:
        self._forget_readings()

    def _detected(self, sensor: Sensor) -> None:
        room = sensor.room
        was_known_clear = self._readings.get(sensor) is False
        newcomer = was_known_clear and self._is_empty(room)
        self._readings[sensor] = True
        self._active_at[room] = self._clock()
        if newcomer:
            logger.info("Someone entered room %s", room)
            self._entered(room)

    def _lost(self, sensor: Sensor) -> None:
        self._active_at[sensor.room] = self._clock()
        if sensor.detects is Detection.MOTION:
            self._readings[sensor] = False
        else:
            self._readings.pop(sensor, None)

    def _is_empty(self, room: str) -> bool:
        presence = self._room_readings(room, Detection.PRESENCE)
        readings = presence or self._room_readings(room, Detection.MOTION)
        if any(reading is not False for reading in readings):
            return False
        quiet_seconds = (
            _LEAVING_OR_FLICKER_SECONDS if presence else self._motion_quiet_seconds
        )
        return self._clock() - self._active_at[room] >= quiet_seconds

    def _room_readings(self, room: str, detects: Detection) -> list[bool | None]:
        return [
            reading
            for sensor, reading in self._readings.items()
            if sensor.room == room and sensor.detects is detects
        ]

    def _forget_readings(self) -> None:
        now = self._clock()
        for sensor in self._sensors:
            unknown = None if sensor.detects is Detection.PRESENCE else False
            self._readings[sensor] = unknown
            self._active_at[sensor.room] = now
