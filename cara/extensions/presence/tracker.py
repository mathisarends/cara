import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic

from cara.situation import Situation, VoiceOrigin, Whereabouts

from .settings import Detection, Sensor

logger = logging.getLogger(__name__)

_HISTORY_SECONDS = 30
_CROSSING_SECONDS = 15
_CLEAR_LAG_SECONDS = 30
_SETTLE_SECONDS = 3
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


@dataclass(frozen=True, slots=True)
class _Departure:
    at: float
    left: bool


class PresenceTracker:
    def __init__(
        self,
        situation: Situation,
        whereabouts: Whereabouts,
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._situation = situation
        self._whereabouts = whereabouts
        self._clock = clock
        self._recent: deque[_Observation] = deque(maxlen=12)
        self._occupied: dict[Sensor, float] = {}
        self._voices: dict[str | None, _Voice] = {}
        self._room: str | None = None
        self._speaker: str | None = None
        self._located_at = 0.0
        self._departure: _Departure | None = None
        self._arrivals: dict[str, float] = {}
        self._inferred = False

    def heard(self, origin: VoiceOrigin) -> None:
        now = self._clock()
        self._expire(now)
        if self._inferred and self._speaker == origin.speaker:
            logger.info(
                "Presence estimate %s, next microphone %s, match=%s",
                self._room,
                origin.room_id,
                self._room == origin.room_id,
            )
        previous = self._voices.get(origin.speaker)
        if (
            origin.speaker is not None
            and previous is not None
            and previous.room != origin.room_id
            and len(self._voices) == 1
        ):
            observation = _Observation(
                now,
                f"same voice heard in {previous.room} and now in {origin.room_id}",
            )
            self._recent.append(observation)
        self._voices[origin.speaker] = _Voice(now, origin.room_id)
        self._forget_estimate()
        self._room = origin.room_id
        self._speaker = origin.speaker
        self._located_at = now
        self._publish(now)

    def light_changed(self, room: str, on: bool) -> None:
        now = self._clock()
        self._expire(now)
        state = "on" if on else "off"
        observation = _Observation(now, f"{room} lights turned {state}")
        self._recent.append(observation)
        self._publish(now)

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
        elif sensor.detects is Detection.PRESENCE:
            self._cleared(sensor, now)
        self._publish(now)

    def disconnected(self) -> None:
        self._occupied.clear()
        self._recent.clear()
        self._forget_estimate()
        self._publish(self._clock())

    def expire(self) -> None:
        now = self._clock()
        self._expire(now)
        self._publish(now)

    def _arrival(self, sensor: Sensor, now: float) -> None:
        room = sensor.room
        motion = sensor.detects is Detection.MOTION
        newcomer = sensor not in self._occupied and not (
            motion and self._is_occupied(room)
        )
        self._record(sensor, now, "motion" if motion else "presence detected")
        if not motion:
            self._occupied.setdefault(sensor, now)
        if self._room is None or not newcomer:
            return
        if room == self._room:
            self._located_at = now
            self._departure = _Departure(now, left=False) if motion else None
            return
        self._arrivals[room] = now
        self._follow(now)

    def _cleared(self, sensor: Sensor, now: float) -> None:
        if self._occupied.pop(sensor, None) is not None:
            self._record(sensor, now, "presence cleared")
        if sensor.room != self._room or self._is_occupied(sensor.room):
            return
        self._departure = _Departure(now, left=True)
        self._inferred = False
        self._follow(now)

    def _expire(self, now: float) -> None:
        while self._recent and now - self._recent[0].at >= _HISTORY_SECONDS:
            self._recent.popleft()
        for speaker, voice in list(self._voices.items()):
            if now - voice.at >= _VOICE_SECONDS:
                del self._voices[speaker]
        for room, at in list(self._arrivals.items()):
            limit = _CLEAR_LAG_SECONDS if self._is_occupied(room) else _CROSSING_SECONDS
            if now - at >= limit:
                del self._arrivals[room]
        self._expire_estimate(now)
        self._follow(now)

    def _follow(self, now: float) -> None:
        room = self._room
        departure = self._departure
        if room is None or departure is None or self._is_occupied(room):
            return
        candidates = [
            arrival for arrival, at in self._arrivals.items() if at >= departure.at
        ]
        if not candidates:
            if not departure.left or now - departure.at < _SETTLE_SECONDS:
                return
            candidates = list(self._arrivals)
        settled = [arrival for arrival in candidates if self._is_occupied(arrival)]
        if len(settled) > 1:
            self._forget_estimate()
            return
        if settled:
            destination = settled[0]
        elif candidates:
            destination = max(candidates, key=self._arrivals.__getitem__)
        else:
            return
        self._room = destination
        self._located_at = now
        self._inferred = True
        self._arrivals.clear()
        settled_there = self._is_occupied(destination)
        self._departure = None if settled_there else _Departure(now, left=False)

    def _expire_estimate(self, now: float) -> None:
        room = self._room
        if room is None:
            return
        departure = self._departure
        if departure is not None and now - departure.at >= _CROSSING_SECONDS:
            if departure.left:
                self._forget_estimate()
                return
            self._departure = None
        unsupported = self._departure is None and not self._is_occupied(room)
        if unsupported and now - self._located_at >= _VOICE_SECONDS:
            self._forget_estimate()

    def _is_occupied(self, room: str) -> bool:
        return any(sensor.room == room for sensor in self._occupied)

    def _record(self, sensor: Sensor, now: float, description: str) -> None:
        place = sensor.room
        if sensor.area is not None:
            place += f" ({sensor.area})"
        observation = _Observation(now, f"{place} {description}", sensor)
        self._recent.append(observation)

    def _forget_estimate(self) -> None:
        self._room = None
        self._speaker = None
        self._departure = None
        self._arrivals.clear()
        self._inferred = False

    def _publish(self, now: float) -> None:
        self._whereabouts.locate(self._room)
        parts = []
        if self._recent:
            events = ", then ".join(item.text for item in self._recent)
            parts.append(f"Recent events, oldest first: {events}.")
        reported = {
            sensor.room
            for sensor, at in self._occupied.items()
            if now - at < _PRESENCE_SECONDS
        }
        if reported:
            rooms = sorted(reported)
            parts.append(f"Presence last reported in {', '.join(rooms)}.")
        if self._inferred:
            parts.append(f"The last speaker may have moved to {self._room}.")
        if parts:
            parts.append(
                "Sensors cannot identify people. Use this only as context. "
                "Keep the microphone room and explicit destinations authoritative."
            )
        else:
            parts.append("No current presence estimate.")
        self._situation.update("presence", " ".join(parts))
