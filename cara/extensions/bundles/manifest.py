from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

type _ServerName = Annotated[
    str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$", max_length=32)
]
type _Text = Annotated[str, Field(min_length=1)]


class _McpServer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: _ServerName
    include_tools: tuple[_Text, ...] | None = None
    readonly_tools: tuple[_Text, ...] = ()
    skills: bool = False
    server_instructions: bool = False


class StdioServer(_McpServer):
    """An MCP server that runs as a subprocess of Cara."""

    command: _Text
    args: tuple[str, ...] = ()
    # Names only: the values come from Cara's environment, never from the bundle.
    env: tuple[_Text, ...] = ()


class HttpServer(_McpServer):
    """An MCP server that Cara reaches over HTTP."""

    url: _Text


class BundleManifest(BaseModel):
    """The contents of a bundle's ``bundle.yaml``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    description: Annotated[str, Field(min_length=1, max_length=200)]
    version: _Text | None = None
    mcp_servers: tuple[StdioServer | HttpServer, ...] = ()
