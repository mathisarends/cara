import asyncio
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import httpx2
import pytest
from harnessed.testing import mount_plugin

from cara.plugins.clock import Clock
from cara.plugins.location import Location


def test_clock_resolves_date_and_weekday_across_the_date_line():
    instant = datetime.fromisoformat("2026-11-30T02:00:00+00:00")

    async def exercise():
        clock = Clock()
        async with mount_plugin(clock) as plugin:
            with patch("cara.plugins.clock.datetime") as clock_time:
                clock_time.now.side_effect = instant.astimezone
                west = await plugin.local_datetime("Pacific/Honolulu")
                east = await plugin.local_datetime("Pacific/Kiritimati")
            assert west.local_datetime.isoformat() == "2026-11-29T16:00:00-10:00"
            assert east.local_datetime.isoformat() == "2026-11-30T16:00:00+14:00"
            assert east.weekday == instant.astimezone(ZoneInfo(east.timezone)).strftime(
                "%A"
            )
            with pytest.raises(ValueError, match="IANA"):
                await plugin.local_datetime("Mars/Olympus")

    asyncio.run(exercise())


def test_device_coordinates_survive_locality_outage(monkeypatch):
    monkeypatch.setenv("CARA_DEVICE_COORDINATES", "52.52015,13.41021")

    async def offline(transport, request):
        assert request.url.params["lat"] == "52.52"
        assert request.url.params["lon"] == "13.41"
        return httpx2.Response(503)

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", offline)

    async def exercise():
        location = Location()
        async with mount_plugin(location) as plugin:
            position = await plugin.device_location()
            assert position.source == "fixed installation"
            assert (position.latitude, position.longitude) == (52.52015, 13.41021)
            assert position.locality is None
            monkeypatch.setenv("CARA_DEVICE_COORDINATES", "120,35")
            with pytest.raises(ValueError, match="latitude,longitude"):
                await plugin.device_location()

    asyncio.run(exercise())
