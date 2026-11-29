from datetime import datetime

from pydantic import BaseModel

from cara.geo import Coordinates


class Locality(BaseModel):
    city: str | None = None
    district: str | None = None
    postcode: str | None = None
    country: str | None = None


class DevicePosition(Coordinates):
    source: str
    accuracy_m: float | None = None
    measured_at: datetime | None = None
    locality: Locality | None = None
