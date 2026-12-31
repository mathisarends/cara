from collections.abc import Sequence
from typing import override

from harnessed import Plugin
from harnessed.plugins.mcp import MCP, MCPTimeouts, MCPTools
from pydantic import validate_call

from cara.integrations import Integration

from .client import HueriseClient
from .monitor import HueriseMonitor
from .settings import HueriseSettings


@validate_call
def create_integration(settings: HueriseSettings) -> Integration:
    server = MCP.http(
        "huerise",
        url=f"{settings.api_url}/mcp/",
        headers=settings.authorization_headers(),
        timeouts=MCPTimeouts(startup_seconds=3, call_seconds=10),
        tools=MCPTools(
            readonly=(
                "huerise_get_status",
                "huerise_list_scenes",
                "huerise_list_profiles",
                "huerise_list_alarms",
                "huerise_list_runs",
                "huerise_list_active_runs",
            )
        ),
    )
    return Integration(
        name="huerise",
        workers=(HueriseMonitor(HueriseClient(settings)),),
        plugins=(HueriseTools(server),),
    )


class HueriseTools(Plugin):
    def __init__(self, alarm_server: MCP) -> None:
        super().__init__()
        self._alarm_server = alarm_server

    @override
    def mcp_servers(self) -> Sequence[MCP]:
        return (self._alarm_server,)

    @override
    def instructions(self) -> str:
        return (
            "Use huerise__huerise_* tools for sunrise alarms. Huerise runs schedules "
            "independently. Check status and list alarms before scheduling. Resolve "
            "the scene and timezone. wakeTime means full brightness. Use onDate "
            "or weekdays. For changes pass the current expected_revision. Verify "
            "which occurrence skip_next affects. After an uncertain write, check "
            "the schedule before retrying. Use the active run ID for snooze or "
            "cancel_run. Only start a sunrise immediately on explicit request."
        )
