import asyncio
import json

import httpx2
import pytest
from doubles import ScriptedPrompts
from harnessed.models import ToolMessage
from harnessed.testing import ScriptedModel, call, reply

from cara import provider_ring
from cara.agent import CaraAgent
from cara.extensions.web_search import WebSearch
from cara.extensions.web_search.ring import SearchProvider, SearchRing
from cara.provider_ring import ProviderError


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
    agent = CaraAgent(model, plugins=[web_search], runtime_plugins=[prompts])
    asyncio.run(agent.run())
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
                "search.parallel.ai",
                "api.firecrawl.dev",
                "api.keenable.ai",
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


def test_failover_normalizes_rest_results_and_preserves_empty_searches():
    attempts = []

    def respond(request):
        attempts.append(request.url.host)
        if request.url.host == "mcp.exa.ai":
            return httpx2.Response(200, json={"id": 1, "result": {"isError": True}})
        if request.url.host == "search.parallel.ai":
            arguments = json.loads(request.content)["params"]["arguments"]
            session_id = arguments.pop("session_id")
            assert isinstance(session_id, str) and session_id
            assert arguments == {"objective": "python", "search_queries": ["python"]}
            return httpx2.Response(200, text="malformed")
        if request.url.host == "api.firecrawl.dev":
            assert json.loads(request.content) == {"query": "python", "limit": 5}
            return httpx2.Response(200, json={"success": True, "data": {"web": []}})
        assert request.headers["X-Keenable-Title"] == "cara"
        assert json.loads(request.content) == {"query": "python", "max_results": 5}
        hit = {"url": "https://python.org", "description": "Python"}
        return httpx2.Response(200, json={"results": [hit]})

    async def exercise():
        transport = httpx2.MockTransport(respond)
        async with httpx2.AsyncClient(transport=transport) as client:
            ring = SearchRing(client)
            for _ in range(3):
                result = await ring.search("python", 5)
                assert (
                    result.provider is SearchProvider.FIRECRAWL and result.results == []
                )
            result = await ring.search("python", 5)
            assert result.provider is SearchProvider.KEENABLE
            assert result.results[0].snippet == "Python"
        assert attempts.count("mcp.exa.ai") == attempts.count("search.parallel.ai") == 1

    asyncio.run(exercise())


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
                with pytest.raises(ValueError):
                    await ring.search(query, limit)
            for _ in range(5):
                with pytest.raises(ValueError, match="HTTP 400"):
                    await ring.search("python", 1)
        assert requests == [
            "mcp.exa.ai",
            "search.parallel.ai",
            "api.firecrawl.dev",
            "api.keenable.ai",
            "mcp.exa.ai",
        ]

    asyncio.run(exercise())
