import asyncio
import logging
from datetime import UTC, datetime

import pytest
from harnessed.kernel import Scope
from pydantic import ValidationError
from z2mify import Resynced
from z2mify.testing import FakeZ2M, binary, numeric

from cara.extensions.presence import (
    Presence,
    PresenceSettings,
    PresenceTracker,
    room_sensors,
    zigbee,
)
from cara.extensions.presence.settings import Detection, Sensor
from cara.settings import load_settings
from cara.situation import RoomRouting, Situation, VoiceOrigin, Whereabouts

_SOFA = Sensor(device="sofa", room="lounge", detects=Detection.PRESENCE, area="sofa")
_HALL = Sensor(device="hall/pir", room="hall", detects=Detection.MOTION)
_KITCHEN = Sensor(device="kitchen", room="kitchen", detects=Detection.PRESENCE)
_KITCHEN_DOOR = Sensor(device="kitchen/door", room="kitchen", detects=Detection.MOTION)
_BEDROOM = Sensor(device="bedroom", room="bedroom", detects=Detection.PRESENCE)
_BATHROOM = Sensor(device="bathroom", room="bathroom", detects=Detection.PRESENCE)
_ANNA = VoiceOrigin("lounge", "Anna")


def test_follow_a_single_speaker_and_check_the_prediction_before_the_next_turn(caplog):
    now = 0
    situation = Situation()
    tracker = PresenceTracker(situation, Whereabouts(), clock=lambda: now)
    tracker.sensor_changed(_SOFA, active=True)
    tracker.heard(_ANNA)
    now = 10
    tracker.sensor_changed(_SOFA, active=False)
    now = 13
    tracker.sensor_changed(_HALL, active=True)
    tracker.light_changed("kitchen", on=True)
    assert "may have moved to hall" in situation.reports()["presence"].text
    now = 18
    tracker.sensor_changed(_KITCHEN, active=True)
    report = situation.reports()["presence"].text
    assert "lounge (sofa) presence cleared, then hall motion" in report
    assert "kitchen lights turned on" in report
    assert "may have moved to kitchen" in report
    assert "Anna" not in report

    next_turn = VoiceOrigin("kitchen", "Anna")
    with caplog.at_level(logging.INFO):
        tracker.heard(next_turn)
    assert "estimate kitchen, next microphone kitchen, match=True" in caplog.text
    report = situation.reports()["presence"].text
    assert "same voice heard in lounge and now in kitchen" in report
    assert "may have moved" not in report
    now = 320
    tracker.expire()
    assert situation.reports()["presence"].text == "No current presence estimate."


def test_a_slow_presence_sensor_still_lets_an_unidentified_speaker_go():
    now = 0
    rooms = []
    whereabouts = Whereabouts()
    whereabouts.subscribe(rooms.append)
    situation = Situation()
    tracker = PresenceTracker(situation, whereabouts, clock=lambda: now)
    tracker.sensor_changed(_SOFA, active=True)
    now = 600
    unidentified = VoiceOrigin("lounge")
    tracker.heard(unidentified)
    now = 603
    tracker.sensor_changed(_HALL, active=True)
    now = 606
    tracker.sensor_changed(_KITCHEN, active=True)
    assert rooms == ["lounge"]
    now = 625
    tracker.sensor_changed(_SOFA, active=False)
    assert rooms == ["lounge"]
    now = 628
    tracker.expire()
    assert rooms == ["lounge", "kitchen"]


def test_someone_who_stays_keeps_the_last_speaker_in_the_room():
    now = 0
    rooms = []
    whereabouts = Whereabouts()
    whereabouts.subscribe(rooms.append)
    situation = Situation()
    tracker = PresenceTracker(situation, whereabouts, clock=lambda: now)
    tracker.sensor_changed(_SOFA, active=True)
    tracker.heard(_ANNA)
    ben = VoiceOrigin("kitchen", "Ben")
    tracker.heard(ben)
    back_on_the_sofa = VoiceOrigin("lounge", "Ben")
    tracker.heard(back_on_the_sofa)
    assert rooms == ["lounge", "kitchen", "lounge"]

    tracker.sensor_changed(_HALL, active=True)
    tracker.sensor_changed(_KITCHEN, active=True)
    assert rooms[-1] == "lounge"
    now = 40
    tracker.sensor_changed(_SOFA, active=False)
    assert rooms[-1] == "lounge"
    now = 42
    tracker.sensor_changed(_HALL, active=True)
    assert rooms[-1] == "hall"


def test_people_the_sensors_cannot_tell_apart_do_not_move_the_speaker():
    rooms = []
    whereabouts = Whereabouts()
    whereabouts.subscribe(rooms.append)
    situation = Situation()
    tracker = PresenceTracker(situation, whereabouts, clock=lambda: 0)
    tracker.sensor_changed(_KITCHEN, active=True)
    tracker.sensor_changed(_SOFA, active=True)
    tracker.heard(_ANNA)
    tracker.sensor_changed(_SOFA, active=False)
    tracker.sensor_changed(_KITCHEN_DOOR, active=True)
    assert rooms == ["lounge"]
    tracker.sensor_changed(_HALL, active=True)
    assert rooms == ["lounge", "hall"]

    tracker.sensor_changed(_SOFA, active=True)
    tracker.heard(_ANNA)
    tracker.sensor_changed(_BEDROOM, active=True)
    tracker.sensor_changed(_BATHROOM, active=True)
    tracker.sensor_changed(_SOFA, active=False)
    tracker.sensor_changed(_HALL, active=True)
    assert rooms == ["lounge", "hall", "lounge"]
    assert "may have moved" not in situation.reports()["presence"].text


def test_someone_who_shows_up_after_the_room_emptied_is_the_speaker():
    now = 0
    rooms = []
    whereabouts = Whereabouts()
    whereabouts.subscribe(rooms.append)
    situation = Situation()
    tracker = PresenceTracker(situation, whereabouts, clock=lambda: now)
    tracker.sensor_changed(_SOFA, active=True)
    tracker.heard(_ANNA)
    now = 5
    tracker.sensor_changed(_BEDROOM, active=True)
    now = 10
    tracker.sensor_changed(_SOFA, active=False)
    now = 11
    tracker.sensor_changed(_HALL, active=True)
    now = 15
    tracker.sensor_changed(_KITCHEN, active=True)
    assert rooms == ["lounge", "hall", "kitchen"]


def test_motion_elsewhere_cannot_move_a_seated_speaker_or_revive_an_old_departure():
    now = 0
    situation = Situation()
    tracker = PresenceTracker(situation, Whereabouts(), clock=lambda: now)
    tracker.sensor_changed(_SOFA, active=True)
    tracker.heard(_ANNA)
    tracker.sensor_changed(_HALL, active=True)
    assert "may have moved" not in situation.reports()["presence"].text
    tracker.heard(_ANNA)
    tracker.sensor_changed(_SOFA, active=False)
    now = 20
    tracker.sensor_changed(_KITCHEN, active=True)
    assert "may have moved" not in situation.reports()["presence"].text


def test_reconnection_cannot_replay_a_person_into_a_room():
    broker = FakeZ2M()
    radar = binary("presence")
    ieee = "0x0000000000000004"
    broker.add_device("kitchen", ieee=ieee, exposes=[radar])
    sensor = Sensor(device=ieee, room="kitchen", detects=Detection.PRESENCE)
    situation = Situation()
    tracker = PresenceTracker(situation, Whereabouts(), clock=lambda: 0)
    client = broker.client()
    sensors = zigbee.ZigbeeSensors(
        client,
        (sensor,),
        changed=tracker.sensor_changed,
        disconnected=tracker.disconnected,
    )
    client.on(None, sensors.handle)
    recovered = asyncio.Event()
    client.on(Resynced, lambda event: recovered.set())

    async def scenario():
        async with asyncio.timeout(5), client:
            await broker.report("kitchen", {"presence": True})
            assert "kitchen" in situation.reports()["presence"].text
            await broker.drop_connections()
            await recovered.wait()
            assert "kitchen" not in situation.reports()["presence"].text
            broker.rename_device("kitchen", "counter")
            await broker.report("counter", {"presence": False})
            await broker.report("counter", {"presence": True})
            assert "kitchen presence detected" in situation.reports()["presence"].text

    asyncio.run(scenario())


def test_only_fresh_zigbee_changes_count_and_outages_invalidate_the_estimate(
    monkeypatch,
):
    broker = FakeZ2M()
    occupancy = binary("occupancy")
    light = numeric("illuminance", unit="lx")
    broker.add_device("hall/pir", ieee="0x0000000000000001", exposes=[occupancy, light])
    broker.add_device("sofa", ieee="0x0000000000000002", exposes=[occupancy])
    broker.add_device("other", ieee="0x0000000000000003", exposes=[occupancy])
    now = datetime(2026, 12, 12, 12, tzinfo=UTC)
    client = broker.client(clock=lambda: now)
    monkeypatch.setattr(zigbee, "connect_sensors", lambda settings: client)
    situation = Situation()
    settings = PresenceSettings()
    tracker = PresenceTracker(situation, Whereabouts(), clock=lambda: 0)
    plugin = Presence(settings, (_HALL, _SOFA), tracker)

    async def scenario():
        await broker.report("hall/pir", {"occupancy": True})
        async with asyncio.timeout(5), Scope() as scope:
            await scope.plugin(plugin)
            while not client.connected:
                await asyncio.sleep(0)
            await broker.settle()
            await broker.report("hall/pir", {"illuminance": 80})
            await broker.report("other", {"occupancy": True})
            assert "presence" not in situation.reports()
            await broker.report("sofa", {"occupancy": True})
            tracker.heard(_ANNA)
            await broker.report("sofa", {"occupancy": False})
            await broker.report("hall/pir", {"occupancy": False})
            await broker.report("hall/pir", {"occupancy": True})
            await broker.report("hall/pir", {"illuminance": 81})
            report = situation.reports()["presence"].text
            assert report.count("hall motion") == 1
            assert "may have moved to hall" in report
            await broker.set_availability("hall/pir", online=False)
            report = situation.reports()["presence"].text
            assert "hall" not in report
            await broker.set_bridge_state(online=False)
            await broker.report("sofa", {"occupancy": True})
            assert (
                situation.reports()["presence"].text == "No current presence estimate."
            )
            await broker.set_bridge_state(online=True)
            await broker.report("sofa", {"occupancy": False})
            await broker.report(
                "sofa", {"occupancy": True, "last_seen": "2026-12-11T12:00:00Z"}
            )
            assert "sofa" not in situation.reports()["presence"].text
        assert not client.connected
        assert broker.commands == []

    asyncio.run(scenario(), loop_factory=asyncio.SelectorEventLoop)


def test_shutdown_while_waiting_for_the_registry(monkeypatch):
    broker = FakeZ2M(publish_registry=False)
    client = broker.client(ready_timeout=None)
    monkeypatch.setattr(zigbee, "connect_sensors", lambda settings: client)
    settings = PresenceSettings()
    situation = Situation()
    tracker = PresenceTracker(situation, Whereabouts())
    plugin = Presence(settings, (_HALL,), tracker)

    async def scenario():
        async with asyncio.timeout(5), Scope() as scope:
            await scope.plugin(plugin)
            while not client.connected:
                await asyncio.sleep(0.01)
        assert not client.connected

    asyncio.run(scenario())


def test_sensors_inherit_the_room_and_device_addresses_stay_out_of_the_prompt(tmp_path):
    path = tmp_path / "cara.yml"
    path.write_text(
        """rooms:
  hall:
    name: Hall
    microphones: [local]
    speech_output: local
    sensors: {motion: hall/pir}
  lounge:
    name: Lounge
    sensors:
      presence:
        - {device: sofa, area: sofa}
        - "0x0000000000000003"
""",
        encoding="utf-8",
    )
    settings = load_settings(path)
    table = Sensor(
        device="0x0000000000000003", room="lounge", detects=Detection.PRESENCE
    )
    assert room_sensors(settings.rooms) == (_HALL, _SOFA, table)

    async def select_output(speech, music):
        raise AssertionError("Reading room context cannot switch outputs")

    routing = RoomRouting(
        settings.rooms, default_output="local", select_output=select_output
    )
    instructions = routing.instructions({})
    assert "Lounge" in instructions
    assert table.device not in instructions
    assert _HALL.device not in instructions


def test_a_device_cannot_report_activity_for_two_rooms(tmp_path):
    path = tmp_path / "cara.yml"
    path.write_text(
        """rooms:
  hall:
    name: Hall
    microphones: [local]
    speech_output: local
    sensors: {motion: hall/pir}
  lounge:
    name: Lounge
    sensors: {presence: hall/pir}
""",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match=r"hall/pir.*assigned more than once"):
        load_settings(path)
