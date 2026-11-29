import re
from typing import Literal, TypedDict
from uuid import uuid4

import httpx2
from pydantic import AliasChoices, AliasPath, BaseModel, Field


class SearchHit(BaseModel):
    url: str = Field(min_length=1)
    title: str = ""
    snippet: str = ""


class _VendorHit(SearchHit):
    snippet: str = Field(
        default="", validation_alias=AliasChoices("snippet", "description")
    )
    excerpts: list[str] = Field(default_factory=list)


class _SearchResponse(BaseModel):
    results: list[_VendorHit]


class _FirecrawlResponse(BaseModel):
    success: Literal[True]
    results: list[_VendorHit] = Field(validation_alias=AliasPath("data", "web"))


class _ExaArguments(TypedDict):
    query: str
    numResults: int


class _ParallelArguments(TypedDict):
    objective: str
    search_queries: list[str]
    session_id: str


class _McpContent(BaseModel):
    type: str
    text: str | None = None


class _McpResult(BaseModel):
    is_error: bool = Field(default=False, alias="isError")
    content: list[_McpContent] = Field(default_factory=list)


class _McpMessage(BaseModel):
    id: int | str | None = None
    result: _McpResult | None = None


_PARALLEL_SESSION = uuid4().hex


class ProviderError(RuntimeError):
    """The provider could not serve a search or returned an invalid response."""


def _hits(rows: list[_VendorHit], limit: int) -> list[SearchHit]:
    return [
        SearchHit(
            url=row.url,
            title=row.title,
            snippet=(row.snippet or " ".join(row.excerpts))[:1000],
        )
        for row in rows[:limit]
    ]


async def _mcp_text(
    *,
    http_client: httpx2.AsyncClient,
    url: str,
    tool: str,
    arguments: _ExaArguments | _ParallelArguments,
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
        events = httpx2.EventSource(response)
        payloads = (event.data for event in events if event.data)
    else:
        payloads = (response.content,)
    for payload in payloads:
        message = _McpMessage.model_validate_json(payload)
        if message.id != 1:
            continue
        result = message.result
        if result is None or result.is_error:
            raise ProviderError("MCP tool call failed")
        for part in result.content:
            if part.type == "text" and part.text is not None:
                return part.text
    raise ProviderError("Missing MCP search result")


def _exa_hits(text: str, limit: int) -> list[SearchHit]:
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
        text = await _mcp_text(
            http_client=self._http_client,
            url="https://mcp.exa.ai/mcp",
            tool="web_search_exa",
            arguments={"query": query, "numResults": limit},
        )
        return _exa_hits(text, limit)


class Parallel:
    def __init__(self, http_client: httpx2.AsyncClient) -> None:
        self._http_client = http_client

    async def __call__(self, query: str, limit: int) -> list[SearchHit]:
        text = await _mcp_text(
            http_client=self._http_client,
            url="https://search.parallel.ai/mcp",
            tool="web_search",
            arguments={
                "objective": query,
                "search_queries": [query],
                "session_id": _PARALLEL_SESSION,
            },
        )
        payload = _SearchResponse.model_validate_json(text)
        return _hits(payload.results, limit)


class Firecrawl:
    def __init__(self, http_client: httpx2.AsyncClient) -> None:
        self._http_client = http_client

    async def __call__(self, query: str, limit: int) -> list[SearchHit]:
        response = await self._http_client.post(
            "https://api.firecrawl.dev/v2/search",
            json={"query": query, "limit": limit},
        )
        response.raise_for_status()
        payload = _FirecrawlResponse.model_validate_json(response.content)
        return _hits(payload.results, limit)


class Keenable:
    def __init__(self, http_client: httpx2.AsyncClient) -> None:
        self._http_client = http_client

    async def __call__(self, query: str, limit: int) -> list[SearchHit]:
        response = await self._http_client.post(
            "https://api.keenable.ai/v1/search/public",
            headers={"X-Keenable-Title": "cara"},
            json={"query": query, "max_results": limit},
        )
        response.raise_for_status()
        payload = _SearchResponse.model_validate_json(response.content)
        return _hits(payload.results, limit)
