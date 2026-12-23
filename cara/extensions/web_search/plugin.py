import httpx2
from harnessed import Plugin, PluginScope, tool

from .ring import SearchResult, SearchRing


class WebSearch(Plugin):
    async def setup(self, scope: PluginScope) -> None:
        http_client = httpx2.AsyncClient(headers={"User-Agent": "cara"})
        await scope.enter(http_client)
        self._search_ring = SearchRing(http_client)

    @tool(
        description=(
            "Search the public web for sources with URLs and snippets. Choose a "
            "limit from 1 to 10."
        ),
        readonly=True,
        parallel=True,
    )
    async def web_search(self, query: str, limit: int = 5) -> SearchResult:
        return await self._search_ring.search(query, limit)
