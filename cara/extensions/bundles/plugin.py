import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from typing import NamedTuple, override

from harnessed import (
    Instructions,
    Plugin,
    PluginScope,
    PluginState,
    SystemPrompt,
    hook,
    needs,
    observes,
    tool,
)
from harnessed.hooks import SessionOpened
from harnessed.kernel import run_sync
from harnessed.plugins.mcp import MCP
from harnessed.runtime.mounts import SessionMounts
from harnessed.sessions import SessionContext
from harnessed.skills import SkillSource
from harnessed.tools import ToolError

from cara.extensions.bundles.library import (
    INSTRUCTIONS_FILE,
    MANIFEST_FILE,
    PLUGIN_FILE,
    SKILLS_DIRECTORY,
    BundleError,
    BundleFiles,
    BundleLibrary,
    BundleName,
)
from cara.extensions.bundles.loader import load_plugin, unload_module
from cara.extensions.bundles.manifest import HttpServer, StdioServer
from cara.extensions.guardrails import ProgramAllowlist

logger = logging.getLogger(__name__)


class Bundle(Plugin):
    """One bundle's instructions, skills, MCP servers and programs.

    The programs join the allowlist while the bundle is active, if Cara
    restricts run_command at all.
    """

    _allowlist = observes(ProgramAllowlist)

    def __init__(self, files: BundleFiles) -> None:
        super().__init__(name=f"bundle:{files.name}")
        self._files = files

    @override
    def instructions(self) -> SystemPrompt:
        if self._files.instructions is None:
            return SystemPrompt()
        title = f"Bundle {self._files.name}"
        return SystemPrompt(Instructions(title=title, text=self._files.instructions))

    @override
    def skills(self) -> Sequence[SkillSource]:
        if self._files.skills is None:
            return ()
        return (self._files.skills,)

    @override
    def mcp_servers(self) -> Sequence[MCP]:
        return [
            _mcp_server(self._files.name, server)
            for server in self._files.manifest.mcp_servers
        ]

    @override
    async def setup(self, scope: PluginScope) -> None:
        programs = self._files.manifest.programs
        if programs and self._allowlist is not None:
            revoke = self._allowlist.allow(programs)
            scope.effect(revoke)


class BundleAction(StrEnum):
    """Stable keys that approvals and hooks use to select the bundle tools."""

    LIST = "list_bundles"
    ENABLE = "enable_bundle"
    DISABLE = "disable_bundle"


@dataclass(frozen=True, slots=True)
class BundleStatus:
    name: str
    enabled: bool
    active: bool
    description: str | None = None
    problem: str | None = None


class _ActiveBundle(NamedTuple):
    mounts: tuple[str, ...]
    module: str | None


class Bundles(Plugin, slot="bundles"):
    """Activate the bundles in Cara's workspace while she runs.

    A bundle is a folder that packages one capability: instructions, skills,
    MCP servers, programs and an optional plugin of its own. Enabled bundles are
    activated in every session, so they survive new conversations and restarts.
    A bundle's plugin.py runs in this process with Cara's privileges; gate
    ``BundleAction.ENABLE`` with approvals where that matters.
    """

    _mounts = needs(SessionMounts)
    _session = needs(SessionContext)
    _active = PluginState[dict[str, _ActiveBundle]](dict)

    def __init__(self, bundle_library: BundleLibrary) -> None:
        super().__init__()
        self._bundle_library = bundle_library

    @override
    def instructions(self) -> SystemPrompt:
        directory = self._bundle_library.directory.as_posix()
        return SystemPrompt(
            Instructions(
                title="Bundles",
                text=(
                    "A bundle packages one capability in a folder "
                    f"{directory}/<name>/, where the name uses lowercase letters, "
                    "digits and hyphens. The folder contains:\n"
                    f"- {MANIFEST_FILE} (required): `description` in one line, "
                    "optional `version`, `programs` that run_command may start, "
                    "and `mcp_servers`, each either `{name, command, args, env}` "
                    "for a local server, where `env` lists environment variable "
                    "names, or `{name, url}` for a remote one.\n"
                    f"- {INSTRUCTIONS_FILE}: text that joins your instructions.\n"
                    f"- {SKILLS_DIRECTORY}/<skill>/SKILL.md: skills of the bundle.\n"
                    f"- {PLUGIN_FILE}: exactly one harnessed.Plugin subclass whose "
                    "constructor takes no arguments, for tools of its own.\n"
                    "Call enable_bundle to activate a bundle in this and every later "
                    "conversation. Its tools are available from the next step on. "
                    "Call enable_bundle again after you change a bundle's files, and "
                    "disable_bundle to remove it. list_bundles shows every bundle."
                ),
            )
        )

    @override
    async def teardown(self, scope: PluginScope) -> None:
        for name in tuple(self._active):
            await self._deactivate(name)

    @hook(SessionOpened)
    async def restore(self, event: SessionOpened) -> None:
        """Activate the enabled bundles; a broken bundle never blocks the session."""
        for name in await self._bundle_library.enabled():
            try:
                await self._activate(name)
            except Exception as error:
                # Bundle files and code come from Cara or the user and may be broken.
                logger.warning("Bundle %s was not activated", name, exc_info=error)

    @tool(action=BundleAction.LIST, readonly=True)
    async def list_bundles(self) -> list[BundleStatus]:
        """List the bundles with their description and whether they are enabled."""
        enabled = set(await self._bundle_library.enabled())
        statuses: list[BundleStatus] = []
        for name in await self._bundle_library.names():
            is_enabled = name in enabled
            is_active = name in self._active
            try:
                files = await self._bundle_library.read(name)
            except BundleError as error:
                status = BundleStatus(name, is_enabled, is_active, problem=str(error))
            else:
                description = files.manifest.description
                status = BundleStatus(
                    name, is_enabled, is_active, description=description
                )
            statuses.append(status)
        return statuses

    @tool(action=BundleAction.ENABLE)
    async def enable_bundle(self, name: BundleName) -> str:
        """Activate a bundle now and in every later conversation, or reload its changed files."""
        try:
            added = await self._activate(name)
        except BundleError as error:
            raise ToolError(str(error)) from error
        except Exception as error:
            # Activation runs code that Cara or the user wrote; report it to the model.
            raise ToolError(
                f"Bundle {name!r} could not be activated: "
                f"{type(error).__name__}: {error}"
            ) from error
        await self._bundle_library.enable(name)
        tools = ", ".join(added) if added else "none"
        return f"Enabled bundle {name!r}. New tools from the next step on: {tools}."

    @tool(action=BundleAction.DISABLE)
    async def disable_bundle(self, name: BundleName) -> str:
        """Remove a bundle with its tools, skills and instructions, also from later conversations."""
        enabled = await self._bundle_library.enabled()
        if name not in self._active and name not in enabled:
            raise ToolError(f"Bundle {name!r} is not enabled")
        if name in self._active:
            await self._deactivate(name)
        await self._bundle_library.disable(name)
        return f"Disabled bundle {name!r}. Its tools are gone from the next step on."

    async def _activate(self, name: str) -> list[str]:
        """Mount the bundle's current files, replacing an active version of it."""
        files = await self._bundle_library.read(name)
        loaded = None
        if files.plugin is not None:
            # A plugin.py that fails to import leaves the active version in place.
            loaded = await run_sync(partial(load_plugin, name, files.plugin))
        if name in self._active:
            await self._deactivate(name)
        before = self._session.tools.names
        mounts: list[str] = []
        try:
            bundle = Bundle(files)
            await self._mounts.mount(_mount_name(name), bundle)
            mounts.append(_mount_name(name))
            if loaded is not None:
                await self._mounts.mount(_plugin_mount_name(name), loaded.plugin)
                mounts.append(_plugin_mount_name(name))
        except BaseException:
            for mount in reversed(mounts):
                await self._mounts.unmount(mount)
            if loaded is not None:
                unload_module(loaded.module)
            raise
        module = None if loaded is None else loaded.module
        self._active[name] = _ActiveBundle(tuple(mounts), module)
        return sorted(self._session.tools.names - before)

    async def _deactivate(self, name: str) -> None:
        active = self._active.pop(name)
        for mount in reversed(active.mounts):
            if mount in self._mounts:
                await self._mounts.unmount(mount)
        if active.module is not None:
            unload_module(active.module)


def _mount_name(bundle: str) -> str:
    return f"bundle:{bundle}"


def _plugin_mount_name(bundle: str) -> str:
    return f"bundle:{bundle}:plugin"


def _mcp_server(bundle: str, server: StdioServer | HttpServer) -> MCP:
    match server:
        case StdioServer():
            return MCP.stdio(
                server.name,
                command=server.command,
                args=server.args,
                env=_environment(bundle, server.env),
                include_tools=server.include_tools,
                readonly_tools=server.readonly_tools,
            )
        case HttpServer():
            return MCP.http(
                server.name,
                url=server.url,
                include_tools=server.include_tools,
                readonly_tools=server.readonly_tools,
            )


def _environment(bundle: str, names: Sequence[str]) -> dict[str, str] | None:
    if not names:
        return None
    missing = [name for name in names if name not in os.environ]
    if missing:
        raise BundleError(
            f"Bundle {bundle!r} needs the environment variables {', '.join(missing)}"
        )
    return {name: os.environ[name] for name in names}
