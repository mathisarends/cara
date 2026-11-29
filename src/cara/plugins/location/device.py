import asyncio
import os
import sys
from datetime import timedelta

from cara.plugins.location.models import DevicePosition


async def device_position() -> DevicePosition:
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
