from datetime import date

import httpx2
from harnessed.tracing import traced
from pydantic import AliasPath, BaseModel, Field

from cara.extensions.weather.coordinates import Coordinates

from .models import Forecast, ForecastDay


class _WttrCondition(BaseModel):
    description: str = Field(
        validation_alias=AliasPath("weatherDesc", 0, "value"), min_length=1
    )


class _WttrCurrent(_WttrCondition):
    temperature_c: float = Field(validation_alias="temp_C")


class _WttrDay(BaseModel):
    date: date
    low_c: float = Field(validation_alias="mintempC")
    high_c: float = Field(validation_alias="maxtempC")
    hourly: list[_WttrCondition] = Field(min_length=1)


class _WttrResponse(BaseModel):
    current: _WttrCurrent = Field(validation_alias=AliasPath("current_condition", 0))
    weather: list[_WttrDay]


class Wttr:
    def __init__(self, *, http_client: httpx2.AsyncClient) -> None:
        self._http_client = http_client

    @traced
    async def __call__(self, coordinates: Coordinates) -> Forecast:
        point = f"{coordinates.latitude:.3f},{coordinates.longitude:.3f}"
        response = await self._http_client.get(
            f"https://wttr.in/{point}", params={"format": "j1"}
        )
        response.raise_for_status()
        data = _WttrResponse.model_validate_json(response.content)
        days = [
            ForecastDay(
                date=day.date,
                low_c=day.low_c,
                high_c=day.high_c,
                conditions=list(
                    dict.fromkeys(hour.description.strip() for hour in day.hourly)
                ),
            )
            for day in data.weather[:3]
        ]
        return Forecast(
            temperature_c=data.current.temperature_c,
            conditions=data.current.description.strip(),
            daily=days,
        )
