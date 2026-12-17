from collections.abc import Awaitable, Callable
from enum import StrEnum

import httpx2
from harnessed import Plugin, PluginScope, tool
from pydantic import BaseModel

from cara.providers import ProviderRing

from .coordinates import Coordinates, Latitude, Longitude
from .geocoding import OpenMeteoGeocoding, Place
from .providers import Forecast, OpenMeteo, Wttr


class WeatherProvider(StrEnum):
    OPEN_METEO = "Open-Meteo"
    WTTR = "wttr.in"


class WeatherReport(BaseModel):
    provider: WeatherProvider
    forecast: Forecast


class Weather(Plugin):
    """Look up places and their weather.

    ``language`` is the ISO 639-1 code for place and country names, so a
    German user finds "Freiburg, Deutschland".
    """

    def __init__(self, language: str | None = None) -> None:
        super().__init__()
        self._language = language

    async def setup(self, scope: PluginScope) -> None:
        http_client = httpx2.AsyncClient(
            headers={"User-Agent": "Cara (https://github.com/mathisarends/cara)"}
        )
        await scope.enter(http_client)
        self._place_lookup = OpenMeteoGeocoding(
            http_client=http_client, language=self._language
        )
        providers: tuple[
            tuple[WeatherProvider, Callable[[Coordinates], Awaitable[Forecast]]], ...
        ] = (
            (WeatherProvider.OPEN_METEO, OpenMeteo(http_client=http_client)),
            (WeatherProvider.WTTR, Wttr(http_client=http_client)),
        )
        self._forecast = ProviderRing("weather", providers, timeout_seconds=8)

    @tool(
        description=(
            "Find coordinates for a town or postcode. Confirm the town for a bare "
            "postcode, ambiguous matches or results inconsistent with the user's "
            "location."
        ),
        readonly=True,
    )
    async def find_place(self, place: str) -> list[Place]:
        return await self._place_lookup(place)

    @tool(
        description=(
            "Get current weather and a three-day forecast in Celsius.\n\n"
            "Use find_place for a named location whose coordinates you do not know "
            "yet."
        ),
        readonly=True,
    )
    async def weather_forecast(
        self, latitude: Latitude, longitude: Longitude
    ) -> WeatherReport:
        coordinates = Coordinates(latitude=latitude, longitude=longitude)
        provider, forecast = await self._forecast(coordinates)
        return WeatherReport(provider=provider, forecast=forecast)
