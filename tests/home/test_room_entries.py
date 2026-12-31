import asyncio
from datetime import timedelta

from z2mify import Resynced
from z2mify.testing import FakeZ2M, binary

from cara.home.presence import RoomEntries, zigbee
from cara.home.presence.settings import Detection, Sensor

_COUNTER = Sensor(device="kitchen/counter", room="kitchen", detects=Detection.PRESENCE)
_TABLE = Sensor(device="kitchen/table", room="kitchen", detects=Detection.PRESENCE)
_DOOR = Sensor(device="kitchen/door", room="kitchen", detects=Detection.MOTION)
_HALL = Sensor(device="hall/pir", room="hall", detects=Detection.MOTION)


class _Home:
    def __init__(self, *sensors: Sensor) -> None:
        self.now = 0.0
        self.entered: list[str] = []
        self.entries = RoomEntries(
            sensors,
            self.entered.append,
            motion_quiet=timedelta(minutes=10),
            clock=lambda: self.now,
        )

    def report(self, at: float, sensor: Sensor, *, active: bool | None) -> None:
        self.now = at
        self.entries.sensor_changed(sensor, active=active)


def test_an_empty_room_is_entered_once_until_it_empties_again():
    home = _Home(_COUNTER, _TABLE, _DOOR)
    home.report(0, _COUNTER, active=False)
    home.report(0, _TABLE, active=False)

    home.report(100, _DOOR, active=True)
    home.report(103, _COUNTER, active=True)
    home.report(200, _DOOR, active=False)
    home.report(300, _TABLE, active=True)
    home.report(301, _COUNTER, active=False)
    home.report(400, _DOOR, active=True)
    assert home.entered == ["kitchen"]

    home.report(490, _DOOR, active=False)
    home.report(500, _TABLE, active=False)
    home.report(505, _DOOR, active=True)
    assert home.entered == ["kitchen"]
    home.report(560, _COUNTER, active=True)
    assert home.entered == ["kitchen", "kitchen"]


def test_a_flickering_radar_does_not_let_a_seated_person_enter_again():
    home = _Home(_COUNTER)
    home.report(0, _COUNTER, active=False)
    home.report(100, _COUNTER, active=True)
    home.report(900, _COUNTER, active=False)
    home.report(910, _COUNTER, active=True)
    assert home.entered == ["kitchen"]


def test_someone_present_since_before_the_start_or_an_outage_did_not_enter():
    home = _Home(_COUNTER)
    home.report(3600, _COUNTER, active=True)
    assert home.entered == []
    home.report(3700, _COUNTER, active=False)
    home.entries.disconnected()
    home.report(7200, _COUNTER, active=True)
    assert home.entered == []

    home.report(7300, _COUNTER, active=False)
    home.report(7400, _COUNTER, active=True)
    assert home.entered == ["kitchen"]


def test_a_radar_that_comes_back_does_not_bring_someone_in():
    home = _Home(_COUNTER, _TABLE)
    home.report(0, _COUNTER, active=False)
    home.report(0, _TABLE, active=False)
    home.report(100, _TABLE, active=True)
    home.report(200, _TABLE, active=None)
    home.report(900, _TABLE, active=True)
    assert home.entered == ["kitchen"]

    home.report(1000, _TABLE, active=None)
    home.report(1100, _COUNTER, active=True)
    assert home.entered == ["kitchen", "kitchen"]


def test_a_room_with_only_a_motion_sensor_empties_after_a_quiet_period():
    home = _Home(_HALL)
    home.report(300, _HALL, active=True)
    assert home.entered == []
    home.report(1500, _HALL, active=False)
    home.report(2000, _HALL, active=True)
    assert home.entered == []

    home.report(2100, _HALL, active=False)
    home.report(2700, _HALL, active=True)
    assert home.entered == ["hall"]


async def test_standing_zigbee_reports_tell_an_empty_room_from_an_occupied_one():
    broker = FakeZ2M()
    broker.add_device("kitchen/counter", exposes=[binary("presence")])
    await broker.report("kitchen/counter", {"presence": False})
    home = _Home(_COUNTER)
    client = broker.client()
    sensors = zigbee.ZigbeeSensors(
        client,
        (_COUNTER,),
        changed=home.entries.sensor_changed,
        reported=home.entries.sensor_reported,
        disconnected=home.entries.disconnected,
    )
    client.on(None, sensors.handle)
    resynced = asyncio.Event()
    client.on(Resynced, lambda event: resynced.set())

    async with asyncio.timeout(5), client:
        home.now = 100
        await broker.report("kitchen/counter", {"presence": True})
        assert home.entered == ["kitchen"]

        await broker.drop_connections()
        await resynced.wait()
        home.now = 200
        await broker.report("kitchen/counter", {"presence": True})
        assert home.entered == ["kitchen"]

        await broker.report("kitchen/counter", {"presence": False})
        await broker.drop_connections()
        resynced.clear()
        await resynced.wait()
        home.now = 300
        await broker.report("kitchen/counter", {"presence": True})
    assert home.entered == ["kitchen", "kitchen"]
