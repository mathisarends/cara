import httpx2
from pydantic import AliasPath, BaseModel, Field, ValidationError

from cara.geo import Coordinates
from cara.plugins.location.models import Locality


class _PhotonResponse(BaseModel):
    locality: Locality | None = Field(
        default=None, validation_alias=AliasPath("features", 0, "properties")
    )


class Photon:
    def __init__(self, *, http_client: httpx2.AsyncClient) -> None:
        self._http_client = http_client

    async def __call__(self, coordinates: Coordinates) -> Locality | None:
        # A neighbourhood-scale point suffices to look up the locality.
        try:
            response = await self._http_client.get(
                "https://photon.komoot.io/reverse",
                params={
                    "lat": round(coordinates.latitude, 3),
                    "lon": round(coordinates.longitude, 3),
                },
            )
            response.raise_for_status()
            return _PhotonResponse.model_validate_json(response.content).locality
        except (httpx2.HTTPError, ValidationError):
            return None
