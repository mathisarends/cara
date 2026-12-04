from datetime import date

import httpx2
from harnessed.tracing import traced
from pydantic import BaseModel

from cara.extensions.weather.coordinates import Coordinates
from cara.provider_ring import ProviderError

from .models import Forecast, ForecastDay


class _Current(BaseModel):
    temperature_2m: float
    weather_code: int


class _Daily(BaseModel):
    time: list[date]
    temperature_2m_min: list[float]
    temperature_2m_max: list[float]
    weather_code: list[int]


class _OpenMeteoResponse(BaseModel):
    current: _Current
    daily: _Daily


_WMO = {
    0: "clear",
    1: "mostly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "rime fog",
    51: "light drizzle",
    53: "moderate drizzle",
    55: "heavy drizzle",
    56: "light freezing drizzle",
    57: "heavy freezing drizzle",
    61: "light rain",
    63: "moderate rain",
    65: "heavy rain",
    66: "light freezing rain",
    67: "heavy freezing rain",
    71: "light snow",
    73: "moderate snow",
    75: "heavy snow",
    77: "snow grains",
    80: "light rain showers",
    81: "moderate rain showers",
    82: "violent rain showers",
    85: "light snow showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with light hail",
    99: "thunderstorm with heavy hail",
}


def _condition(code: int) -> str:
    return _WMO.get(code, f"WMO weather code {code}")


class OpenMeteo:
    def __init__(self, *, http_client: httpx2.AsyncClient) -> None:
        self._http_client = http_client

    @traced
    async def __call__(self, coordinates: Coordinates) -> Forecast:
        response = await self._http_client.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": round(coordinates.latitude, 3),
                "longitude": round(coordinates.longitude, 3),
                "timezone": "auto",
                "forecast_days": 3,
                "current": "temperature_2m,weather_code",
                "daily": "temperature_2m_min,temperature_2m_max,weather_code",
            },
        )
        response.raise_for_status()
        data = _OpenMeteoResponse.model_validate_json(response.content)
        daily = data.daily
        try:
            rows = zip(
                daily.time,
                daily.temperature_2m_min,
                daily.temperature_2m_max,
                daily.weather_code,
                strict=True,
            )
            days = [
                ForecastDay(
                    date=day, low_c=low, high_c=high, conditions=[_condition(code)]
                )
                for day, low, high, code in rows
            ]
        except ValueError as error:
            raise ProviderError("Incomplete Open-Meteo daily forecast") from error
        return Forecast(
            temperature_c=data.current.temperature_2m,
            conditions=_condition(data.current.weather_code),
            daily=days,
        )
