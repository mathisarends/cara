from typing import Literal

import httpx2
from harnessed.tracing import traced
from pydantic import AliasPath, BaseModel, Field

from .models import (
    SearchHit,
    VendorHit,
    normalize_hits,
)


class _FirecrawlRequest(BaseModel):
    query: str
    limit: int


class _FirecrawlResponse(BaseModel):
    success: Literal[True]
    results: list[VendorHit] = Field(validation_alias=AliasPath("data", "web"))


class Firecrawl:
    def __init__(self, http_client: httpx2.AsyncClient) -> None:
        self._http_client = http_client

    @traced
    async def __call__(self, query: str, limit: int) -> list[SearchHit]:
        request = _FirecrawlRequest(query=query, limit=limit)
        response = await self._http_client.post(
            "https://api.firecrawl.dev/v2/search",
            json=request.model_dump(mode="json"),
        )
        response.raise_for_status()
        payload = _FirecrawlResponse.model_validate_json(response.content)
        return normalize_hits(payload.results, limit)
