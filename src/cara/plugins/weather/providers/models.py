from datetime import date

from pydantic import BaseModel, Field


class ForecastDay(BaseModel):
    date: date
    low_c: float
    high_c: float
    conditions: list[str]


class Forecast(BaseModel):
    temperature_c: float
    conditions: str
    daily: list[ForecastDay] = Field(min_length=3, max_length=3)
