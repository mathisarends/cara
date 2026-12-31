"""Walk through the home in cara.yml without owning a single sensor.

Publishes what Zigbee2MQTT would publish for the motion and presence sensors
listed under ``rooms`` to the MQTT broker Cara listens on. A running Cara then
believes that you walk from room to room, takes her reply along and carries out
what you asked for when someone enters a room.

A broker for the simulation:

    docker run --rm -p 1883:1883 eclipse-mosquitto mosquitto -c /mosquitto-no-auth.conf

Type the rooms as you go:

    uv run python scripts/simulate_home.py

Or walk a fixed route, staying a few seconds in each room:

    uv run python scripts/simulate_home.py arbeitszimmer flur wohnzimmer --pause 3

A step such as ``ben:wohnzimmer`` moves a second person, whom the sensors
cannot tell from you. It refuses to publish where a real Zigbee2MQTT bridge
is running.
"""

import argparse
import asyncio
import contextlib
import json
import os
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import NamedTuple

import aiomqtt
from z2mify.testing import FakeZ2M, binary
from z2mify.transport import BrokerAddress, Message

from cara.home.presence import room_sensors
from cara.settings import load_settings

_CLIENT_ID = "cara-simulated-home"
_BRIDGE_PROBE_SECONDS = 1.0
_QUIT_WORDS = frozenset({"q", "quit", "exit"})
_YOU = "you"


class _Step(NamedTuple):
    person: str
    room_id: str


class _SimulatedSensor:
    """A sensor as Zigbee2MQTT names it and the reading it publishes."""

    def __init__(self, name: str, *, sees_seated_person: bool) -> None:
        self._name = name
        self._sees_seated_person = sees_seated_person

    @property
    def name(self) -> str:
        return self._name

    @property
    def sees_seated_person(self) -> bool:
        return self._sees_seated_person

    @property
    def reading(self) -> str:
        return "presence" if self._sees_seated_person else "occupancy"


class _SimulatedHome:
    """The sensors of every room and the people who walk between them."""

    def __init__(
        self,
        mqtt_client: aiomqtt.Client,
        base_topic: str,
        sensors_by_room: Mapping[str, list[_SimulatedSensor]],
        *,
        clear_delay_seconds: float,
    ) -> None:
        self._mqtt_client = mqtt_client
        self._base_topic = base_topic
        self._sensors_by_room = sensors_by_room
        self._clear_delay_seconds = clear_delay_seconds
        self._rooms: dict[str, str] = {}
        # Names of the sensors that currently report someone.
        self._active: set[str] = set()
        # Rooms whose presence sensors still report the people who left.
        self._clearing: dict[str, asyncio.Task[None]] = {}

    @property
    def whereabouts(self) -> str:
        if not self._rooms:
            return "nobody home"
        return ", ".join(f"{person}: {room}" for person, room in self._rooms.items())

    async def report_empty(self) -> None:
        """Clear every presence sensor, so the first visit counts as entering."""
        for room_id, sensors in self._sensors_by_room.items():
            for sensor in sensors:
                if sensor.sees_seated_person:
                    await self._report(room_id, sensor, active=False)

    async def enter(self, step: _Step) -> None:
        """Let the person leave their room and trip the sensors of the next."""
        previous = self._rooms.get(step.person)
        if previous == step.room_id:
            return
        self._rooms[step.person] = step.room_id
        if previous is not None and previous not in self._rooms.values():
            await self._emptied(previous)
        returning = self._clearing.pop(step.room_id, None)
        if returning is not None:
            returning.cancel()
        for sensor in self._sensors_by_room.get(step.room_id, ()):
            if sensor.sees_seated_person and sensor.name in self._active:
                # It reports someone already and cannot count a second person.
                continue
            if sensor.name in self._active:
                # A motion sensor rests before it sees the next movement.
                await self._report(step.room_id, sensor, active=False)
            await self._report(step.room_id, sensor, active=True)

    async def close(self) -> None:
        clearing = list(self._clearing.values())
        self._clearing.clear()
        for task in clearing:
            task.cancel()
        await asyncio.gather(*clearing, return_exceptions=True)

    async def _emptied(self, room_id: str) -> None:
        for sensor in self._sensors_by_room.get(room_id, ()):
            if not sensor.sees_seated_person:
                await self._report(room_id, sensor, active=False)
        if self._clear_delay_seconds <= 0:
            await self._clear_presence(room_id)
            return
        # A radar keeps reporting presence for a while after the room emptied.
        clearing = self._clear_presence(
            room_id, after_seconds=self._clear_delay_seconds
        )
        self._clearing[room_id] = asyncio.create_task(clearing)

    async def _clear_presence(self, room_id: str, after_seconds: float = 0.0) -> None:
        await asyncio.sleep(after_seconds)
        for sensor in self._sensors_by_room.get(room_id, ()):
            if sensor.sees_seated_person:
                await self._report(room_id, sensor, active=False)
        self._clearing.pop(room_id, None)

    async def _report(
        self, room_id: str, sensor: _SimulatedSensor, *, active: bool
    ) -> None:
        if active:
            self._active.add(sensor.name)
        else:
            self._active.discard(sensor.name)
        payload = json.dumps({sensor.reading: active})
        await self._mqtt_client.publish(f"{self._base_topic}/{sensor.name}", payload)
        print(f"  {room_id}: {sensor.name} {sensor.reading}={str(active).lower()}")


async def _simulate(arguments: argparse.Namespace) -> None:
    settings = load_settings(arguments.config)
    sensors = room_sensors(settings.rooms)
    if not sensors:
        sys.exit(
            f"{arguments.config} lists no sensors under rooms; "
            "see docs/setup.md#room-activity"
        )
    route = [_step(text) for text in arguments.route]
    unknown = [step.room_id for step in route if step.room_id not in settings.rooms]
    if unknown:
        sys.exit(f"No room is called {', '.join(unknown)}")

    base_topic = settings.presence.base_topic
    bridge = FakeZ2M(base_topic=base_topic)
    sensors_by_room: dict[str, list[_SimulatedSensor]] = {}
    for index, sensor in enumerate(sensors):
        simulated = _SimulatedSensor(
            # A sensor configured by its address keeps it and gets a made-up name.
            f"simulated/{index}" if sensor.device.startswith("0x") else sensor.device,
            sees_seated_person=sensor.detects == "presence",
        )
        ieee = sensor.device if sensor.device.startswith("0x") else None
        exposes = [binary(simulated.reading)]
        bridge.add_device(simulated.name, ieee=ieee, exposes=exposes)
        sensors_by_room.setdefault(sensor.room, []).append(simulated)
    registry = bridge.retained("#")

    address = BrokerAddress.parse(settings.presence.broker)
    mqtt_client = aiomqtt.Client(
        address.host,
        address.port,
        username=os.environ.get("MQTT_USERNAME"),
        password=os.environ.get("MQTT_PASSWORD"),
        identifier=_CLIENT_ID,
    )
    try:
        async with mqtt_client:
            if await _real_bridge_runs(mqtt_client, base_topic):
                sys.exit(
                    f"A Zigbee2MQTT bridge already publishes to {base_topic} on "
                    f"{address.host}:{address.port}. Simulate on another broker "
                    "or under another presence.base_topic."
                )
            await _publish_retained(mqtt_client, registry)
            home = _SimulatedHome(
                mqtt_client,
                base_topic,
                sensors_by_room,
                clear_delay_seconds=arguments.clear_delay,
            )
            try:
                await home.report_empty()
                if route:
                    await _walk(home, route, arguments.pause)
                else:
                    await _walk_as_typed(home, settings.rooms)
            finally:
                await home.close()
                # Leave no made-up devices behind for a later, real bridge.
                await _publish_retained(mqtt_client, registry, clear=True)
    except aiomqtt.MqttError as error:
        sys.exit(
            f"No MQTT broker at {address.host}:{address.port} ({error}). Start one:\n"
            "  docker run --rm -p 1883:1883 eclipse-mosquitto "
            "mosquitto -c /mosquitto-no-auth.conf"
        )


def _step(text: str) -> _Step:
    """Read ``room`` as your step and ``person:room`` as someone else's."""
    person, separator, room_id = text.strip().rpartition(":")
    return _Step(person.strip() if separator else _YOU, room_id.strip())


async def _real_bridge_runs(mqtt_client: aiomqtt.Client, base_topic: str) -> bool:
    """Whether Zigbee2MQTT has announced itself; the simulation never does."""
    topic = f"{base_topic}/bridge/info"
    await mqtt_client.subscribe(topic)
    try:
        async with asyncio.timeout(_BRIDGE_PROBE_SECONDS):
            async for _ in mqtt_client.messages:
                return True
    except TimeoutError:
        pass
    finally:
        await mqtt_client.unsubscribe(topic)
    return False


async def _publish_retained(
    mqtt_client: aiomqtt.Client, registry: Iterable[Message], *, clear: bool = False
) -> None:
    for message in registry:
        payload = b"" if clear else message.payload
        await mqtt_client.publish(message.topic, payload, retain=True)


async def _walk(home: _SimulatedHome, route: list[_Step], pause_seconds: float) -> None:
    for step in route:
        print(f"{step.person} -> {step.room_id}")
        await home.enter(step)
        await asyncio.sleep(pause_seconds)


async def _walk_as_typed(home: _SimulatedHome, rooms: Iterable[str]) -> None:
    known = list(rooms)
    print(f"Rooms: {', '.join(known)}")
    print("Type a room to walk into it, name:room to move someone else, q to stop.")
    while True:
        try:
            line = await asyncio.to_thread(input, f"[{home.whereabouts}] > ")
        except EOFError:
            return
        if line.strip() in _QUIT_WORDS:
            return
        if not line.strip():
            continue
        step = _step(line)
        if step.room_id not in known:
            print(f"  No room is called {step.room_id}.")
            continue
        await home.enter(step)


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Walk through the home in cara.yml without owning a sensor."
    )
    parser.add_argument(
        "route",
        nargs="*",
        help=(
            "Rooms to walk through in order, or name:room for someone else; "
            "without them you type the steps."
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path.home() / ".cara" / "cara.yml",
        help="The cara.yml whose rooms and sensors to simulate.",
    )
    parser.add_argument(
        "--pause",
        type=float,
        default=3.0,
        help="Seconds to wait after each step of a route.",
    )
    parser.add_argument(
        "--clear-delay",
        type=float,
        default=0.0,
        help=(
            "Seconds a presence sensor keeps reporting people who left, "
            "as real radars do."
        ),
    )
    return parser.parse_args()


if __name__ == "__main__":
    # aiomqtt needs a selector loop, which is not the default on Windows.
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_simulate(_arguments()), loop_factory=loop_factory)
