from uuid import uuid4

import httpx2
from pydantic import BaseModel

from cara.extensions.web_search.providers.mcp import call_tool_for_text
from cara.extensions.web_search.providers.models import (
    SearchHit,
    SearchResponse,
    normalize_hits,
)

_PARALLEL_SESSION = uuid4().hex


class _ParallelArguments(BaseModel):
    objective: str
    search_queries: list[str]
    session_id: str


class Parallel:
    def __init__(self, http_client: httpx2.AsyncClient) -> None:
        self._http_client = http_client

    async def __call__(self, query: str, limit: int) -> list[SearchHit]:
        arguments = _ParallelArguments(
            objective=query,
            search_queries=[query],
            session_id=_PARALLEL_SESSION,
        )
        text = await call_tool_for_text(
            http_client=self._http_client,
            url="https://search.parallel.ai/mcp",
            tool="web_search",
            arguments=arguments,
        )
        payload = SearchResponse.model_validate_json(text)
        return normalize_hits(payload.results, limit)
