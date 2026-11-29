import asyncio
import os
import sys
from datetime import datetime, timedelta

import httpx2
from harnessed import Plugin, PluginScope, tool
from pydantic import AliasPath, BaseModel, Field, ValidationError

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


class _PhotonResponse(BaseModel):
    locality: Locality | None = Field(
        default=None, validation_alias=AliasPath("features", 0, "properties")
    )


async def _device_position() -> DevicePosition:
    fixed_coordinates = os.environ.get("CARA_DEVICE_COORDINATES")
    if fixed_coordinates is not None:
        try:
            lat, lon = map(float, fixed_coordinates.split(","))
            return DevicePosition(
                latitude=lat, longitude=lon, source="fixed installation"
            )
        except ValueError as error:
            raise ValueError(
                "Set CARA_DEVICE_COORDINATES to latitude,longitude."
            ) from error

    if sys.platform != "win32":
        raise ValueError(
            "Device position unavailable. Ask for the town or postcode, or set CARA_DEVICE_COORDINATES for a fixed installation."
        )

    from winrt.windows.devices.geolocation import (
        GeolocationAccessStatus,
        Geolocator,
        PositionAccuracy,
    )

    try:
        async with asyncio.timeout(15):
            if (
                await Geolocator.request_access_async()
                != GeolocationAccessStatus.ALLOWED
            ):
                raise ValueError(
                    "Windows location access is unavailable. Ask for the town or postcode."
                )
            geolocator = Geolocator()
            geolocator.desired_accuracy = PositionAccuracy.HIGH
            max_age = timedelta(minutes=1)
            timeout = timedelta(seconds=10)
            position = await geolocator.get_geoposition_async(max_age, timeout)
    except OSError as error:
        raise ValueError(
            "No device position available. Ask for the town or postcode."
        ) from error
    coordinate = position.coordinate
    point = coordinate.point.position
    return DevicePosition(
        latitude=point.latitude,
        longitude=point.longitude,
        accuracy_m=coordinate.accuracy,
        measured_at=coordinate.timestamp,
        source=f"Windows {coordinate.position_source.name.lower()}",
    )


class Location(Plugin):
    async def setup(self, scope: PluginScope) -> None:
        self._http_client = httpx2.AsyncClient(timeout=3)
        await scope.enter(self._http_client)

    @tool(readonly=True)
    async def device_location(self) -> DevicePosition:
        """Locate the device for nearby weather or shops. Use locality for web searches.

        For opening hours, check local_datetime and the specific branch's published
        hours for that date. Ask which branch if the location is ambiguous.
        """
        position = await _device_position()
        # A neighbourhood-scale point suffices to look up the locality.
        try:
            response = await self._http_client.get(
                "https://photon.komoot.io/reverse",
                params={
                    "lat": round(position.latitude, 3),
                    "lon": round(position.longitude, 3),
                },
            )
            response.raise_for_status()
            position.locality = _PhotonResponse.model_validate_json(
                response.content
            ).locality
        except (httpx2.HTTPError, ValidationError):
            pass  # The device coordinates remain usable when reverse geocoding is offline.
        return position
