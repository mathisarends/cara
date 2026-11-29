import httpx2
from pydantic import BaseModel, Field

from cara.plugins.web_search.providers.models import ProviderError


class _McpContent(BaseModel):
    type: str
    text: str | None = None


class _McpResult(BaseModel):
    is_error: bool = Field(default=False, validation_alias="isError")
    content: list[_McpContent] = Field(default_factory=list)


class _McpMessage(BaseModel):
    id: int | str | None = None
    result: _McpResult | None = None


async def call_tool_for_text(
    *,
    http_client: httpx2.AsyncClient,
    url: str,
    tool: str,
    arguments: BaseModel,
) -> str:
    response = await http_client.post(
        url,
        headers={"Accept": "application/json, text/event-stream"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": tool,
                "arguments": arguments.model_dump(mode="json", by_alias=True),
            },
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
