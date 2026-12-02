import asyncio

from harnessed import Plugin, PluginScope, SystemPrompt, tool
from harnessed.integrations.sandbox.process import finish
from harnessed.models import ToolResult
from harnessed.plugins.shell.background import CommandResult, command_result

from cara.tool_workspace.workspace import ToolWorkspace


class WorkspaceRuntime(Plugin):
    def __init__(self, tool_workspace: ToolWorkspace) -> None:
        super().__init__()
        self._tool_workspace = tool_workspace

    async def setup(self, scope: PluginScope) -> None:
        scope.effect(self._tool_workspace.close)


def _result(snapshot: dict) -> ToolResult:
    command = CommandResult(**snapshot)
    return command_result(command)


class WorkspaceTools(Plugin):
    def __init__(self, tool_workspace: ToolWorkspace) -> None:
        super().__init__()
        self._tool_workspace = tool_workspace

    def instructions(self) -> SystemPrompt:
        return SystemPrompt(
            "Use the Linux tool workspace for CLIs and scripts. Check workspace_skills for "
            "existing procedures. Install required Debian packages with install_packages. "
            "Commands run in /workspace. Install Python CLIs with python -m pip install --user, "
            "or put standalone executables in /workspace/bin. Use argv, or sh -c for shell syntax. Write reusable "
            "scripts in scripts/ and skills/<name>/SKILL.md with YAML name and description. "
            "Read a skill by name before using it. Background command IDs survive new conversations."
        )

    @tool(timeout_seconds=600)
    async def install_packages(self, packages: list[str]) -> list[str]:
        """Add Debian packages and activate the rebuilt environment after active commands finish."""
        return await self._tool_workspace.install(packages)

    @tool(timeout_seconds=600)
    async def run_command(
        self, argv: list[str], timeout_seconds: float = 30
    ) -> ToolResult:
        """Run argv to completion with closed stdin. Return bounded output and exit status."""
        snapshot = await self._tool_workspace.start(
            argv, timeout_seconds, interactive=False
        )
        key = snapshot["command_id"]
        try:
            while snapshot["state"] == "running":
                await asyncio.sleep(0.1)
                snapshot = await self._tool_workspace.command("read", key)
        except asyncio.CancelledError:
            await finish(self._tool_workspace.command("terminate", key))
            raise
        return _result(snapshot)

    @tool(timeout_seconds=600)
    async def start_command(
        self, argv: list[str], timeout_seconds: float = 600
    ) -> ToolResult:
        """Launch an interactive or background command and return its command ID."""
        snapshot = await self._tool_workspace.start(argv, timeout_seconds)
        return _result(snapshot)

    @tool(readonly=True)
    async def list_commands(self) -> list[dict]:
        """List retained commands across conversations, with IDs, arguments and states."""
        return await self._tool_workspace.jobs()

    @tool(readonly=True)
    async def read_command(self, command_id: str) -> ToolResult:
        """Read the process state and bounded stdout and stderr."""
        snapshot = await self._tool_workspace.command("read", command_id)
        return _result(snapshot)

    @tool
    async def write_command(
        self, command_id: str, text: str, eof: bool = False
    ) -> ToolResult:
        """Send UTF-8 stdin and optionally close it."""
        snapshot = await self._tool_workspace.command(
            "write", command_id, text=text, eof=eof
        )
        return _result(snapshot)

    @tool
    async def terminate_command(self, command_id: str) -> ToolResult:
        """Stop a command and its process group."""
        snapshot = await self._tool_workspace.command("terminate", command_id)
        return _result(snapshot)

    @tool(readonly=True, timeout_seconds=600)
    async def workspace_skills(self, name: str | None = None) -> str | list[dict]:
        """List skill descriptions or load a named SKILL.md from the current workspace."""
        return await self._tool_workspace.skills(name)
