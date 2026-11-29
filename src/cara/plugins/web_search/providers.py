import json
import re
from uuid import uuid4

import httpx
from httpx_sse import EventSource
from pydantic import AliasChoices, BaseModel, Field, TypeAdapter


class SearchHit(BaseModel):
    url: str = Field(min_length=1)
    title: str = ""
    snippet: str = ""


class _VendorHit(SearchHit):
    snippet: str = Field(
        default="", validation_alias=AliasChoices("snippet", "description")
    )
    excerpts: list[str] = Field(default_factory=list)


_HITS = TypeAdapter(list[_VendorHit])
_PARALLEL_SESSION = uuid4().hex


class ProviderError(RuntimeError):
    """The provider could not serve a search or returned an invalid response."""


def _hits(rows: object, limit: int) -> list[SearchHit]:
    return [
        SearchHit(
            url=row.url,
            title=row.title,
            snippet=(row.snippet or " ".join(row.excerpts))[:1000],
        )
        for row in _HITS.validate_python(rows)[:limit]
    ]


async def _mcp_text(
    http_client: httpx.AsyncClient,
    url: str,
    tool: str,
    arguments: dict,
) -> str:
    response = await http_client.post(
        url,
        headers={"Accept": "application/json, text/event-stream"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
    )
    response.raise_for_status()
    if "text/event-stream" in response.headers.get("content-type", ""):
        events = EventSource(response)
        messages = (event.json() for event in events.iter_sse() if event.data)
    else:
        messages = (response.json(),)
    for message in messages:
        if not isinstance(message, dict) or message.get("id") != 1:
            continue
        result = message.get("result")
        if not isinstance(result, dict) or result.get("isError"):
            raise ProviderError("MCP tool call failed")
        for part in result.get("content", []):
            if (
                isinstance(part, dict)
                and part.get("type") == "text"
                and isinstance(part.get("text"), str)
            ):
                return part["text"]
    raise ProviderError("Missing MCP search result")


async def exa(
    http_client: httpx.AsyncClient, query: str, limit: int
) -> list[SearchHit]:
    text = await _mcp_text(
        http_client,
        "https://mcp.exa.ai/mcp",
        "web_search_exa",
        {"query": query, "numResults": limit},
    )
    hits = []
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


async def parallel(
    http_client: httpx.AsyncClient, query: str, limit: int
) -> list[SearchHit]:
    text = await _mcp_text(
        http_client,
        "https://search.parallel.ai/mcp",
        "web_search",
        {
            "objective": query,
            "search_queries": [query],
            "session_id": _PARALLEL_SESSION,
        },
    )
    return _hits(json.loads(text)["results"], limit)


async def firecrawl(
    http_client: httpx.AsyncClient, query: str, limit: int
) -> list[SearchHit]:
    response = await http_client.post(
        "https://api.firecrawl.dev/v2/search",
        json={"query": query, "limit": limit},
    )
    response.raise_for_status()
    payload = response.json()
    if not payload["success"]:
        raise ProviderError("Firecrawl search failed")
    return _hits(payload["data"]["web"], limit)


async def keenable(
    http_client: httpx.AsyncClient, query: str, limit: int
) -> list[SearchHit]:
    response = await http_client.post(
        "https://api.keenable.ai/v1/search/public",
        headers={"X-Keenable-Title": "cara"},
        json={"query": query, "max_results": limit},
    )
    response.raise_for_status()
    return _hits(response.json()["results"], limit)
