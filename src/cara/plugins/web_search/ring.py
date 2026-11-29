import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from time import monotonic

import httpx2
from pydantic import BaseModel, ValidationError

from cara.plugins.web_search import providers
from cara.plugins.web_search.providers import ProviderError, SearchHit

type _Search = Callable[[str, int], Awaitable[list[SearchHit]]]

logger = logging.getLogger(__name__)
_COOLDOWN_SECONDS = 60


class SearchProvider(StrEnum):
    EXA = "exa"
    PARALLEL = "parallel"
    FIRECRAWL = "firecrawl"
    KEENABLE = "keenable"


class SearchResult(BaseModel):
    provider: SearchProvider
    results: list[SearchHit]


@dataclass
class _Circuit:
    retry_at: float = 0
    probing: bool = False


class SearchRing:
    def __init__(self, http_client: httpx2.AsyncClient) -> None:
        self._providers: tuple[tuple[SearchProvider, _Search], ...] = (
            (SearchProvider.EXA, providers.Exa(http_client=http_client)),
            (SearchProvider.PARALLEL, providers.Parallel(http_client=http_client)),
            (SearchProvider.FIRECRAWL, providers.Firecrawl(http_client=http_client)),
            (SearchProvider.KEENABLE, providers.Keenable(http_client=http_client)),
        )
        self._circuits = [_Circuit() for _ in self._providers]
        self._cursor = 0

    async def search(self, query: str, limit: int) -> SearchResult:
        query = query.strip()
        if not query or not 1 <= limit <= 10:
            raise ValueError(
                "Supply a non-empty search query and a limit between 1 and 10."
            )
        start = self._cursor
        count = len(self._providers)
        self._cursor = (start + 1) % count
        for offset in range(count):
            index = (start + offset) % count
            circuit = self._circuits[index]
            if circuit.probing or monotonic() < circuit.retry_at:
                continue
            provider_name, search = self._providers[index]
            circuit.probing = circuit.retry_at > 0
            try:
                async with asyncio.timeout(8):
                    hits = await search(query, limit)
            except httpx2.HTTPStatusError as error:
                status = error.response.status_code
                if status in (400, 413, 422):
                    raise ValueError(
                        f"{provider_name} rejected the search request (HTTP {status})."
                    ) from error
                reason = f"HTTP {status}"
            except (
                httpx2.RequestError,
                TimeoutError,
                ProviderError,
                ValidationError,
            ) as error:
                reason = type(error).__name__
            else:
                if circuit.probing:
                    self._circuits[index] = _Circuit()
                return SearchResult(provider=provider_name, results=hits)
            finally:
                circuit.probing = False
            # Replace the state so older in-flight requests cannot reopen a recovered circuit.
            if self._circuits[index] is circuit:
                self._circuits[index] = _Circuit(
                    retry_at=monotonic() + _COOLDOWN_SECONDS
                )
                logger.warning(
                    "Web search provider %s unavailable (%s)", provider_name, reason
                )
        raise ProviderError(
            "All web search providers are temporarily unavailable. Try again later."
        )
