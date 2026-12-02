from collections.abc import Awaitable, Callable
from enum import StrEnum

import httpx2
from harnessed import Plugin, PluginScope, tool
from pydantic import BaseModel

from cara.extensions.provider_ring import ProviderRing
from cara.extensions.weather.coordinates import Coordinates, Latitude, Longitude
from cara.extensions.weather.geocoding import OpenMeteoGeocoding, Place
from cara.extensions.weather.providers import Forecast, OpenMeteo, Wttr


class WeatherProvider(StrEnum):
    OPEN_METEO = "Open-Meteo"
    WTTR = "wttr.in"


class WeatherReport(BaseModel):
    provider: WeatherProvider
    forecast: Forecast


class Weather(Plugin):
    async def setup(self, scope: PluginScope) -> None:
        http_client = httpx2.AsyncClient(
            headers={"User-Agent": "Cara (https://github.com/mathisarends/cara)"}
        )
        await scope.enter(http_client)
        self._place_lookup = OpenMeteoGeocoding(http_client=http_client)
        providers: tuple[
            tuple[WeatherProvider, Callable[[Coordinates], Awaitable[Forecast]]], ...
        ] = (
            (WeatherProvider.OPEN_METEO, OpenMeteo(http_client=http_client)),
            (WeatherProvider.WTTR, Wttr(http_client=http_client)),
        )
        self._forecast = ProviderRing("weather", providers, rotate=False)

    @tool(readonly=True)
    async def find_place(self, place: str) -> list[Place]:
        """Find coordinates for a town or postcode. Confirm the town for a bare postcode,
        ambiguous matches or results inconsistent with the user's location.
        """
        return await self._place_lookup(place)

    @tool(readonly=True)
    async def weather_forecast(
        self, latitude: Latitude, longitude: Longitude
    ) -> WeatherReport:
        """Get current weather and a three-day forecast in Celsius. Use find_place for named locations."""
        coordinates = Coordinates(latitude=latitude, longitude=longitude)
        provider, forecast = await self._forecast(coordinates)
        return WeatherReport(provider=provider, forecast=forecast)
