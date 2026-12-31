import os
from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from z2mify import (
    Z2M,
    AnyEvent,
    AvailabilityChanged,
    BridgeStateChanged,
    ConnectionLost,
    Device,
    DeviceRemoved,
    DeviceRenamed,
    Occupancy,
    Presence,
    Resynced,
    StateReported,
    ValueChanged,
)

from .settings import Detection, PresenceSettings, Sensor

_MAX_AGE_SECONDS = 15


class SensorChanged(Protocol):
    def __call__(self, sensor: Sensor, *, active: bool | None) -> None: ...


class SensorReported(Protocol):
    def __call__(self, sensor: Sensor, *, active: bool) -> None: ...


class ZigbeeSensors:
    def __init__(
        self,
        zigbee: Z2M,
        sensors: tuple[Sensor, ...],
        *,
        changed: SensorChanged,
        reported: SensorReported,
        disconnected: Callable[[], object],
    ) -> None:
        self._zigbee = zigbee
        self._sensors = {sensor.device: sensor for sensor in sensors}
        self._changed = changed
        self._reported = reported
        self._disconnected = disconnected
        self._latest: dict[str, datetime] = {}
        self._resyncing = False

    def handle(self, event: AnyEvent) -> None:
        match event:
            case ConnectionLost():
                self._resyncing = True
                self._disconnected()
            case Resynced():
                self._resyncing = False
            case BridgeStateChanged(online=False):
                self._disconnected()
            case DeviceRenamed(device=device, old_name=old_name):
                if old_name in self._sensors and device.ieee not in self._sensors:
                    self._changed(self._sensors[old_name], active=None)
            case (
                DeviceRemoved(device=device)
                | AvailabilityChanged(device=device, available=False)
            ):
                if sensor := self._sensor(device):
                    self._changed(sensor, active=None)
            case StateReported() if (
                self._zigbee.bridge_online is not False
                and event.device_state.available is not False
            ):
                self._standing(event)
            case ValueChanged(retained=False) if (
                self._zigbee.bridge_online
                and not self._resyncing
                and event.device_state.available is not False
            ):
                self._reading(event)

    def _standing(self, event: StateReported) -> None:
        sensor = self._sensor(event.device)
        if sensor is None or sensor.detects is not Detection.PRESENCE:
            return
        kind = Presence if event.device.has(Presence) else Occupancy
        if not event.contains(kind):
            return
        capability = event.device.get(kind)
        present = capability.value
        if present is None:
            return
        arriving = present and capability.name in event.changed and not event.retained
        if not arriving:
            self._reported(sensor, active=present)

    def _reading(self, event: ValueChanged[object]) -> None:
        sensor = self._sensor(event.device)
        if sensor is None or not isinstance(event.new, bool):
            return
        radar = sensor.detects is Detection.PRESENCE and event.device.has(Presence)
        capability = event.capability
        if not isinstance(capability, Occupancy | Presence):
            return
        if isinstance(capability, Presence) != radar:
            return
        stamp = event.device_state.updated_at.get(capability.key, event.at)
        stamp = min(stamp, event.at)
        age_seconds = (event.at - stamp).total_seconds()
        if age_seconds > _MAX_AGE_SECONDS or stamp < self._latest.get(
            sensor.device, stamp
        ):
            return
        self._latest[sensor.device] = stamp
        self._changed(sensor, active=event.new)

    def _sensor(self, device: Device) -> Sensor | None:
        return self._sensors.get(device.ieee) or self._sensors.get(device.name)


def connect_sensors(settings: PresenceSettings) -> Z2M:
    return Z2M(
        settings.broker,
        base_topic=settings.base_topic,
        client_id=settings.client_id,
        username=os.environ.get("MQTT_USERNAME"),
        password=os.environ.get("MQTT_PASSWORD"),
        ready_timeout=None,
    )
