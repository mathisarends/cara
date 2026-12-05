import httpx2
from harnessed.tracing import traced
from pydantic import BaseModel, Field

from .coordinates import Coordinates

_SEARCHED = 10
_RETURNED = 5


class Place(Coordinates):
    name: str
    region: str | None = Field(default=None, validation_alias="admin1")
    country: str | None = None
    country_code: str | None = None


class _Places(BaseModel):
    results: list[Place] = Field(default_factory=list)


class OpenMeteoGeocoding:
    """Look up places by name or postcode.

    Open-Meteo searches names only, so "Freiburg, Deutschland" finds nothing.
    The words after the first comma narrow the town's matches by region or
    country instead; when none fits, every match comes back.
    """

    def __init__(
        self, *, http_client: httpx2.AsyncClient, language: str | None = None
    ) -> None:
        self._http_client = http_client
        self._language = language

    @traced
    async def __call__(self, place: str) -> list[Place]:
        town, _, rest = place.partition(",")
        params: dict[str, str | int] = {"name": town.strip(), "count": _SEARCHED}
        if self._language is not None:
            params["language"] = self._language
        response = await self._http_client.get(
            "https://geocoding-api.open-meteo.com/v1/search", params=params
        )
        response.raise_for_status()
        places = _Places.model_validate_json(response.content).results
        qualifiers = [part.strip().casefold() for part in rest.split(",")]
        qualifiers = [qualifier for qualifier in qualifiers if qualifier]
        matching = [found for found in places if _fits(found, qualifiers)]
        return (matching or places)[:_RETURNED]


def _fits(place: Place, qualifiers: list[str]) -> bool:
    labels = (place.region, place.country, place.country_code)
    known = {label.casefold() for label in labels if label}
    return any(qualifier in known for qualifier in qualifiers)
