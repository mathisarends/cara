import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic

from cara.situation import Situation, VoiceOrigin

from .settings import Detection, Sensor

logger = logging.getLogger(__name__)

_HISTORY_SECONDS = 30
_CROSSING_SECONDS = 15
_VOICE_SECONDS = 60
_PRESENCE_SECONDS = 300


@dataclass(frozen=True, slots=True)
class _Observation:
    at: float
    text: str
    sensor: Sensor | None = None


@dataclass(frozen=True, slots=True)
class _Voice:
    at: float
    room: str


class PresenceTracker:
    def __init__(
        self, situation: Situation, *, clock: Callable[[], float] = monotonic
    ) -> None:
        self._situation = situation
        self._clock = clock
        self._recent: deque[_Observation] = deque(maxlen=12)
        self._occupied: dict[Sensor, float] = {}
        self._voices: dict[str | None, _Voice] = {}
        self._room: str | None = None
        self._departure: float | None = None
        self._inferred = False

    def heard(self, origin: VoiceOrigin) -> None:
        now = self._clock()
        self._expire(now)
        previous = self._voices.get(origin.speaker)
        if origin.speaker is not None and previous is not None:
            if self._inferred:
                logger.info(
                    "Presence estimate %s, next microphone %s, match=%s",
                    self._room,
                    origin.room_id,
                    self._room == origin.room_id,
                )
            if previous.room != origin.room_id and len(self._voices) == 1:
                observation = _Observation(
                    now,
                    f"same voice heard in {previous.room} and now in {origin.room_id}",
                )
                self._recent.append(observation)
        self._voices[origin.speaker] = _Voice(now, origin.room_id)
        self._forget_estimate()
        if origin.speaker is not None and len(self._voices) == 1:
            self._room = origin.room_id
        self._publish()

    def light_changed(self, room: str, on: bool) -> None:
        now = self._clock()
        self._expire(now)
        state = "on" if on else "off"
        observation = _Observation(now, f"{room} lights turned {state}")
        self._recent.append(observation)
        self._publish()

    def sensor_changed(self, sensor: Sensor, active: bool | None) -> None:
        now = self._clock()
        self._expire(now)
        if active is None:
            self._occupied.pop(sensor, None)
            self._recent = deque(
                (item for item in self._recent if item.sensor != sensor),
                maxlen=self._recent.maxlen,
            )
            self._forget_estimate()
        elif active:
            self._arrival(sensor, now)
        elif sensor in self._occupied:
            del self._occupied[sensor]
            self._record(sensor, now, "presence cleared")
            if self._room == sensor.room and not self._occupied:
                self._departure = now
                self._inferred = False
        self._publish()

    def disconnected(self) -> None:
        self._occupied.clear()
        self._recent.clear()
        self._forget_estimate()
        self._publish()

    def expire(self) -> None:
        self._expire(self._clock())
        self._publish()

    def _arrival(self, sensor: Sensor, now: float) -> None:
        room = sensor.room
        motion = sensor.detects is Detection.MOTION
        self._record(sensor, now, "motion" if motion else "presence detected")
        if not motion:
            self._occupied[sensor] = now
        if self._room is None:
            return
        if any(other.room != room for other in self._occupied):
            self._forget_estimate()
            return
        if self._room != room:
            if self._departure is None:
                self._forget_estimate()
                return
            self._room = room
            self._inferred = True
        self._departure = now if motion and not self._occupied else None

    def _record(self, sensor: Sensor, now: float, description: str) -> None:
        place = sensor.room
        if sensor.area is not None:
            place += f" ({sensor.area})"
        observation = _Observation(now, f"{place} {description}", sensor)
        self._recent.append(observation)

    def _expire(self, now: float) -> None:
        while self._recent and now - self._recent[0].at >= _HISTORY_SECONDS:
            self._recent.popleft()
        for sensor, at in list(self._occupied.items()):
            if now - at >= _PRESENCE_SECONDS:
                del self._occupied[sensor]
                self._forget_estimate()
        for speaker, voice in list(self._voices.items()):
            if now - voice.at >= _VOICE_SECONDS:
                del self._voices[speaker]
                self._forget_estimate()
        if self._departure is not None and now - self._departure >= _CROSSING_SECONDS:
            self._forget_estimate()

    def _forget_estimate(self) -> None:
        self._room = None
        self._departure = None
        self._inferred = False

    def _publish(self) -> None:
        parts = []
        if self._recent:
            events = ", then ".join(item.text for item in self._recent)
            parts.append(f"Recent events, oldest first: {events}.")
        if self._occupied:
            occupied = {sensor.room for sensor in self._occupied}
            rooms = sorted(occupied)
            parts.append(f"Presence last reported in {', '.join(rooms)}.")
        if self._inferred:
            parts.append(f"The last recognized speaker may have moved to {self._room}.")
        if parts:
            parts.append(
                "Sensors cannot identify people. Use this only as context. "
                "Keep the microphone room and explicit destinations authoritative."
            )
        else:
            parts.append("No current presence estimate.")
        self._situation.update("presence", " ".join(parts))
