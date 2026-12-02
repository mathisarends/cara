import httpx2
from pydantic import BaseModel

from cara.extensions.web_search.providers.models import (
    SearchHit,
    SearchResponse,
    normalize_hits,
)


class _KeenableRequest(BaseModel):
    query: str
    max_results: int


class Keenable:
    def __init__(self, http_client: httpx2.AsyncClient) -> None:
        self._http_client = http_client

    async def __call__(self, query: str, limit: int) -> list[SearchHit]:
        request = _KeenableRequest(query=query, max_results=limit)
        response = await self._http_client.post(
            "https://api.keenable.ai/v1/search/public",
            headers={"X-Keenable-Title": "cara"},
            json=request.model_dump(mode="json"),
        )
        response.raise_for_status()
        payload = SearchResponse.model_validate_json(response.content)
        return normalize_hits(payload.results, limit)
