import httpx2
from harnessed.tracing import traced
from pydantic import BaseModel, Field

from .coordinates import Coordinates


class Place(Coordinates):
    name: str
    region: str | None = Field(default=None, validation_alias="admin1")
    country: str | None = None


class _Places(BaseModel):
    results: list[Place] = Field(default_factory=list)


class OpenMeteoGeocoding:
    def __init__(self, *, http_client: httpx2.AsyncClient) -> None:
        self._http_client = http_client

    @traced
    async def __call__(self, place: str) -> list[Place]:
        response = await self._http_client.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": place, "count": 5},
        )
        response.raise_for_status()
        return _Places.model_validate_json(response.content).results
