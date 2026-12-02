import re

import httpx2
from pydantic import BaseModel, Field

from cara.extensions.provider_ring import ProviderError
from cara.extensions.web_search.providers.mcp import call_tool_for_text
from cara.extensions.web_search.providers.models import SearchHit


class _ExaArguments(BaseModel):
    query: str
    num_results: int = Field(serialization_alias="numResults")


def _parse_hits(text: str, limit: int) -> list[SearchHit]:
    hits: list[SearchHit] = []
    for block in text.split("\n---\n"):
        url = re.search(r"^URL:[ \t]*(https?://\S+)", block, re.MULTILINE)
        if url:
            title = re.search(r"^Title:[ \t]*(.*)$", block, re.MULTILINE)
            snippet = block.partition("Highlights:")[2].strip()
            hit = SearchHit(
                url=url[1], title=title[1] if title else "", snippet=snippet[:1000]
            )
            hits.append(hit)
    if not hits and not text.lower().strip().startswith("no results"):
        raise ProviderError("Unrecognized Exa search response")
    return hits[:limit]


class Exa:
    def __init__(self, http_client: httpx2.AsyncClient) -> None:
        self._http_client = http_client

    async def __call__(self, query: str, limit: int) -> list[SearchHit]:
        arguments = _ExaArguments(query=query, num_results=limit)
        text = await call_tool_for_text(
            http_client=self._http_client,
            url="https://mcp.exa.ai/mcp",
            tool="web_search_exa",
            arguments=arguments,
        )
        return _parse_hits(text, limit)
