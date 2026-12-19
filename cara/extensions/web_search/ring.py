from collections.abc import Awaitable, Callable
from enum import StrEnum

import httpx2
from pydantic import BaseModel

from cara.providers import ProviderRing

from . import providers
from .providers import SearchHit

type _Search = Callable[[str, int], Awaitable[list[SearchHit]]]


class SearchProvider(StrEnum):
    EXA = "exa"
    PARALLEL = "parallel"
    FIRECRAWL = "firecrawl"
    KEENABLE = "keenable"


class SearchResult(BaseModel):
    provider: SearchProvider
    results: list[SearchHit]


class SearchRing:
    def __init__(self, http_client: httpx2.AsyncClient) -> None:
        # Best results first. Firecrawl comes last because its keyless quota is the scarcest.
        best_providers_first: tuple[tuple[SearchProvider, _Search], ...] = (
            (SearchProvider.EXA, providers.Exa(http_client=http_client)),
            (SearchProvider.KEENABLE, providers.Keenable(http_client=http_client)),
            (SearchProvider.PARALLEL, providers.Parallel(http_client=http_client)),
            (SearchProvider.FIRECRAWL, providers.Firecrawl(http_client=http_client)),
        )
        self._ring = ProviderRing("web search", best_providers_first, timeout_seconds=5)

    async def search(self, query: str, limit: int) -> SearchResult:
        query = query.strip()
        if not query or not 1 <= limit <= 10:
            raise ValueError(
                "Supply a non-empty search query and a limit between 1 and 10."
            )
        provider, hits = await self._ring(query, limit)
        return SearchResult(provider=provider, results=hits)
