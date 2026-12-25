from collections.abc import Mapping
from enum import StrEnum
from typing import Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cara.situation import RoomLabel, RoomSettings


class Detection(StrEnum):
    MOTION = "motion"
    PRESENCE = "presence"


class Sensor(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    device: RoomLabel
    room: RoomLabel
    detects: Detection
    area: RoomLabel | None = None


class PresenceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    broker: str = "mqtt://localhost:1883"
    base_topic: str = Field(default="zigbee2mqtt", pattern=r"^[^+#\s/][^+#\s]*$")
    client_id: str = Field(default="cara-presence", pattern=r"^[\w.-]+$")
    follow: bool = True

    @model_validator(mode="after")
    def _check_broker(self) -> Self:
        address = urlsplit(self.broker)
        if (
            address.scheme not in ("mqtt", "mqtts")
            or not address.hostname
            or address.port == 0
            or address.username is not None
            or address.path not in ("", "/")
            or address.query
            or address.fragment
        ):
            raise ValueError(
                "Use mqtt://host:port or mqtts://host:port without credentials"
            )
        return self


def room_sensors(rooms: Mapping[str, RoomSettings]) -> tuple[Sensor, ...]:
    sensors = []
    for room_id, room in rooms.items():
        for detects, devices in (
            (Detection.MOTION, room.sensors.motion),
            (Detection.PRESENCE, room.sensors.presence),
        ):
            for device in devices:
                sensor = Sensor(
                    room=room_id,
                    device=device.device,
                    detects=detects,
                    area=device.area,
                )
                sensors.append(sensor)
    return tuple(sensors)
