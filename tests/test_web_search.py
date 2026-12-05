import asyncio
import json

import httpx2
import pytest
from doubles import ScriptedPrompts, cara_host
from harnessed.models import ToolMessage
from harnessed.testing import ScriptedModel, call, reply

from cara import run_channels
from cara.extensions.web_search import WebSearch
from cara.extensions.web_search.ring import SearchProvider, SearchRing
from cara.providers import ProviderError
from cara.providers import ring as provider_ring


def test_web_search_returns_sources_through_the_agent(monkeypatch):
    async def respond(transport, request):
        assert request.url.host == "mcp.exa.ai"
        arguments = json.loads(request.content)["params"]["arguments"]
        assert arguments == {"query": "Python", "numResults": 2}
        text = "Title: Python\nURL: https://python.org\nHighlights:\nDie Programmiersprache"
        data = {"id": 1, "result": {"content": [{"type": "text", "text": text}]}}
        return httpx2.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text=f"event: message\ndata: {json.dumps(data)}\n\n",
        )

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    prompts = ScriptedPrompts("Search for Python")
    model = ScriptedModel(
        [call(WebSearch.web_search, query="Python", limit=2), reply("Done.")]
    )
    web_search = WebSearch()
    host = cara_host(model, plugins=[web_search], host_plugins=[prompts])
    asyncio.run(run_channels(host))
    (message,) = [m for m in model.requests[-1].messages if isinstance(m, ToolMessage)]
    assert json.loads(message.text) == {
        "provider": "exa",
        "results": [
            {
                "title": "Python",
                "url": "https://python.org",
                "snippet": "Die Programmiersprache",
            }
        ],
    }


def test_open_circuits_skip_traffic_and_allow_one_recovery_probe(monkeypatch):
    now = 100
    monkeypatch.setattr(provider_ring, "monotonic", lambda: now)
    attempts = []

    async def exercise():
        nonlocal now
        probing = asyncio.Event()
        release = asyncio.Event()

        async def respond(request):
            attempts.append(request.url.host)
            if now == 100 or request.url.host != "search.parallel.ai":
                return httpx2.Response(429)
            probing.set()
            await release.wait()
            payload = {"text": '{"results": []}', "type": "text"}
            return httpx2.Response(
                200, json={"id": 1, "result": {"content": [payload]}}
            )

        transport = httpx2.MockTransport(respond)
        async with httpx2.AsyncClient(transport=transport) as client:
            ring = SearchRing(client)
            for _ in range(2):
                with pytest.raises(ProviderError, match="temporarily unavailable"):
                    await ring.search("python", 1)
            assert attempts == [
                "mcp.exa.ai",
                "api.keenable.ai",
                "search.parallel.ai",
                "api.firecrawl.dev",
            ]
            now += 60
            first = asyncio.create_task(ring.search("python", 1))
            async with asyncio.timeout(2):
                await probing.wait()
            with pytest.raises(ProviderError):
                await ring.search("python", 1)
            assert attempts.count("search.parallel.ai") == 2
            release.set()
            async with asyncio.timeout(2):
                outcome = await first
            assert outcome.provider is SearchProvider.PARALLEL
            assert (await ring.search("python", 1)).results == []

    asyncio.run(exercise())


def _mcp_text(text):
    content = [{"type": "text", "text": text}]
    return httpx2.Response(200, json={"id": 1, "result": {"content": content}})


def test_failover_follows_the_priority_and_returns_to_the_preferred_provider(
    monkeypatch,
):
    now = 100
    monkeypatch.setattr(provider_ring, "monotonic", lambda: now)
    attempts = []

    def respond(request):
        attempts.append(request.url.host)
        if request.url.host == "mcp.exa.ai":
            if now == 100:
                return httpx2.Response(200, json={"id": 1, "result": {"isError": True}})
            return _mcp_text("No results found.")
        if request.url.host == "api.keenable.ai":
            assert request.headers["X-Keenable-Title"] == "cara"
            assert json.loads(request.content) == {"query": "python", "max_results": 5}
            return httpx2.Response(200, text="malformed")
        if request.url.host == "search.parallel.ai":
            arguments = json.loads(request.content)["params"]["arguments"]
            session_id = arguments.pop("session_id")
            assert isinstance(session_id, str)
            assert session_id
            assert arguments == {"objective": "python", "search_queries": ["python"]}
            return httpx2.Response(503)
        assert json.loads(request.content) == {"query": "python", "limit": 5}
        hit = {"url": "https://python.org", "description": "Python"}
        return httpx2.Response(200, json={"success": True, "data": {"web": [hit]}})

    async def exercise():
        nonlocal now
        transport = httpx2.MockTransport(respond)
        async with httpx2.AsyncClient(transport=transport) as client:
            ring = SearchRing(client)
            for _ in range(2):
                result = await ring.search("python", 5)
                assert result.provider is SearchProvider.FIRECRAWL
                assert result.results[0].snippet == "Python"
            now += 60
            result = await ring.search("python", 5)
            assert result.provider is SearchProvider.EXA
            assert result.results == []
        assert attempts == [
            "mcp.exa.ai",
            "api.keenable.ai",
            "search.parallel.ai",
            "api.firecrawl.dev",
            "api.firecrawl.dev",
            "mcp.exa.ai",
        ]

    asyncio.run(exercise())


def test_repeated_failures_back_off_and_honor_retry_after(monkeypatch):
    now = 100
    monkeypatch.setattr(provider_ring, "monotonic", lambda: now)
    probes = {}

    def respond(request):
        probes.setdefault(now, []).append(request.url.host)
        if request.url.host == "api.keenable.ai":
            return httpx2.Response(429, headers={"Retry-After": "600"})
        return httpx2.Response(503)

    async def exercise():
        nonlocal now
        transport = httpx2.MockTransport(respond)
        async with httpx2.AsyncClient(transport=transport) as client:
            ring = SearchRing(client)
            for now in (100, 160, 220, 280, 700):  # noqa: B007 -- moves the clock
                with pytest.raises(ProviderError, match="temporarily unavailable"):
                    await ring.search("python", 1)

    asyncio.run(exercise())
    everyone = [
        "mcp.exa.ai",
        "api.keenable.ai",
        "search.parallel.ai",
        "api.firecrawl.dev",
    ]
    backed_off = ["mcp.exa.ai", "search.parallel.ai", "api.firecrawl.dev"]
    assert probes == {100: everyone, 160: backed_off, 280: backed_off, 700: everyone}


def test_invalid_input_does_not_trip_circuits_or_retry():
    requests = []

    def respond(request):
        requests.append(request.url.host)
        return httpx2.Response(400)

    async def exercise():
        transport = httpx2.MockTransport(respond)
        async with httpx2.AsyncClient(transport=transport) as client:
            ring = SearchRing(client)
            for query, limit in [(" ", 5), ("python", 11)]:
                with pytest.raises(ValueError, match="non-empty search query"):
                    await ring.search(query, limit)
            for _ in range(5):
                with pytest.raises(ValueError, match="HTTP 400"):
                    await ring.search("python", 1)
        assert requests == ["mcp.exa.ai"] * 5

    asyncio.run(exercise())
