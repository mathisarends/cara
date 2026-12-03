import asyncio
from datetime import datetime, timedelta
from uuid import UUID

from hueify import ConnectionStatus, HueApiResponse, Light, Room, Scene
from hueify.models import LightEvent, SceneEvent

from cara.extensions.home_history import HistoryStore
from cara.extensions.home_history.lights import LightRecorder
from cara.extensions.home_history.models import LightChange, Play
from cara.extensions.home_history.profiles import lighting_profile

SETTLE = timedelta(seconds=0.05)
SETTLED = 0.2
MONDAY_EVENING = datetime.fromisoformat("2026-11-30T19:00:00+01:00")


def test_polling_the_same_plays_again_archives_each_play_once(tmp_path):
    async def exercise():
        async with HistoryStore(tmp_path / "history.sqlite3") as history_store:
            first = await history_store.add_plays([_play(0), _play(4)])
            overlapping = await history_store.add_plays([_play(4), _play(8)])
            plays = await history_store.plays()
        return first, overlapping, plays

    first, overlapping, plays = asyncio.run(exercise())

    assert (first, overlapping) == (2, 1)
    assert [play.played_at for play in plays] == [
        MONDAY_EVENING + timedelta(minutes=minutes) for minutes in (8, 4, 0)
    ]
    assert plays[0].artists == ("Tycho", "Ourro")


def test_lights_are_archived_per_room_once_they_settle(tmp_path):
    bridge = _Bridge(on=False)

    async def exercise():
        async with HistoryStore(tmp_path / "history.sqlite3") as history_store:
            recorder = LightRecorder(history_store, bridge, settle=SETTLE)
            recording = asyncio.create_task(recorder.run())
            await asyncio.sleep(SETTLED)
            # Switching on lamp by lamp, then dragging the slider, is one change.
            await bridge.emit(_light_event(bridge.lamps[0], on=True, brightness=30))
            await bridge.emit(_light_event(bridge.lamps[1], on=True, brightness=30))
            await bridge.emit(_light_event(bridge.lamps[0], brightness=60))
            await bridge.emit(_light_event(bridge.lamps[1], brightness=40))
            await asyncio.sleep(SETTLED)
            # Cara's speech feedback brightens a lamp a little.
            await bridge.emit(_light_event(bridge.lamps[0], brightness=68))
            await asyncio.sleep(SETTLED)
            await bridge.emit(SceneEvent(id=bridge.scene, status={"active": "static"}))
            await asyncio.sleep(SETTLED)
            await bridge.emit(_light_event(bridge.lamps[0], on=False))
            await bridge.emit(_light_event(bridge.lamps[1], on=False))
            await asyncio.sleep(SETTLED)
            recording.cancel()
            await asyncio.gather(recording, return_exceptions=True)
            return await history_store.light_changes()

    changes = asyncio.run(exercise())

    assert [
        (change.lights_on, change.brightness, change.scene)
        for change in reversed(changes)
    ] == [(0, None, None), (2, 50, None), (2, 54, "Lesen"), (0, None, None)]
    assert {change.room for change in changes} == {"Wohnzimmer"}
    assert bridge.closed


def test_a_restart_does_not_archive_an_unchanged_room_again(tmp_path):
    async def record_once():
        async with HistoryStore(tmp_path / "history.sqlite3") as history_store:
            recorder = LightRecorder(history_store, _Bridge(on=True), settle=SETTLE)
            recording = asyncio.create_task(recorder.run())
            await asyncio.sleep(SETTLED)
            recording.cancel()
            await asyncio.gather(recording, return_exceptions=True)
            return await history_store.light_changes()

    asyncio.run(record_once())
    changes = asyncio.run(record_once())

    assert len(changes) == 1


def test_lighting_profile_counts_switches_after_all_lights_were_off():
    def change(hour: int, lights_on: int, brightness: int | None) -> LightChange:
        changed_at = MONDAY_EVENING.replace(hour=hour)
        return LightChange(changed_at, "Küche", lights_on, 2, brightness)

    (kitchen,) = lighting_profile(
        [
            change(7, 2, 80),
            change(8, 0, None),
            change(18, 1, 40),
            change(19, 2, 60),
            change(23, 0, None),
        ]
    )

    # The first state is no switch: nobody knows what it was before.
    assert kitchen.times_switched_on == 1
    assert kitchen.usual_on_hours == (18,)
    assert set(kitchen.usual_off_hours) == {8, 23}
    assert kitchen.usual_brightness == 60


class _Bridge:
    """A Hue bridge with one room of two lamps and one scene."""

    def __init__(self, *, on: bool) -> None:
        room_id = UUID(int=1)
        devices = [UUID(int=2), UUID(int=3)]
        self.lamps = [UUID(int=4), UUID(int=5)]
        self.scene = UUID(int=6)
        self.closed = False
        self._handlers: dict[str, object] = {}
        self._connection_handler = None
        lights = [
            Light.model_validate(
                {
                    "id": str(lamp),
                    "owner": {"rid": str(device), "rtype": "device"},
                    "metadata": {"name": f"Lampe {index}"},
                    "on": {"on": on},
                    "dimming": {"brightness": 50.0},
                }
            )
            for index, (lamp, device) in enumerate(zip(self.lamps, devices))
        ]
        room = Room.model_validate(
            {
                "id": str(room_id),
                "metadata": {"name": "Wohnzimmer", "archetype": "living_room"},
                "children": [
                    {"rid": str(device), "rtype": "device"} for device in devices
                ],
            }
        )
        scene = Scene.model_validate(
            {
                "id": str(self.scene),
                "metadata": {"name": "Lesen"},
                "group": {"rid": str(room_id), "rtype": "room"},
            }
        )
        self.lights = _Listing(lights)
        self.rooms = _Listing([room])
        self.scenes = _Listing([scene])

    def on(self, resource_type, handler):
        self._handlers[str(resource_type)] = handler
        return handler

    def on_connection_change(self, handler):
        self._connection_handler = handler
        return handler

    async def start_stream(self) -> None:
        now = datetime.now().astimezone()  # smelt: ignore[tests/nondeterministic-data] -- a connection status carries its wall-clock time.
        status = ConnectionStatus(connected=True, since=now, last_event_at=None)
        await self._connection_handler(status)

    async def emit(self, event) -> None:
        await self._handlers[str(event.type)](event)

    async def close(self) -> None:
        self.closed = True


class _Listing:
    def __init__(self, resources) -> None:
        self._resources = resources

    async def list(self):
        return HueApiResponse(data=self._resources)


def _light_event(
    lamp: UUID, *, on: bool | None = None, brightness: float | None = None
) -> LightEvent:
    fields: dict[str, object] = {"id": str(lamp)}
    if on is not None:
        fields["on"] = {"on": on}
    if brightness is not None:
        fields["dimming"] = {"brightness": brightness}
    return LightEvent.model_validate(fields)


def _play(minutes: int) -> Play:
    return Play(
        played_at=MONDAY_EVENING + timedelta(minutes=minutes),
        track="A Walk",
        artists=("Tycho", "Ourro"),
        album="Dive",
        track_uri=f"spotify:track:{minutes}",
        duration_seconds=315,
        source_type="playlist",
        source_uri="spotify:playlist:focus",
        source_name="Deep Focus",
    )
