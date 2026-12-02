import asyncio
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from harnessed.integrations.sandbox.process import finish

from cara.tool_workspace.container import ToolContainer, build_image


def _package_names(names: list[str]) -> list[str]:
    if not isinstance(names, list) or not all(
        isinstance(name, str) and re.fullmatch(r"[a-z0-9][a-z0-9.+-]*[a-z0-9]", name)
        for name in names
    ):
        raise ValueError("Expected Debian package names, for example ffmpeg or jq")
    return sorted(set(names))


class ToolWorkspace:
    """Own the tool environment and its command handles across conversations."""

    def __init__(self, directory: Path) -> None:
        directory = directory.absolute()
        self._files = directory / "workspace"
        self._manifest = directory / "packages.json"
        self._changes = asyncio.Lock()
        self._container: ToolContainer | None = None
        self._history: dict[str, dict] = {}

    def _installed_packages(self) -> list[str]:
        try:
            return _package_names(
                json.loads(self._manifest.read_text(encoding="utf-8"))
            )
        except FileNotFoundError:
            return []

    async def _launch(self, packages: list[str]) -> ToolContainer:
        self._files.mkdir(parents=True, exist_ok=True)
        if os.name == "posix" and os.getuid() == 0:
            os.chown(self._files, 1000, 1000)
        image = await build_image(packages)
        candidate = ToolContainer()
        try:
            await candidate.start(image, self._files)
        except BaseException:
            await finish(candidate.close())
            raise
        return candidate

    async def _ready(self) -> ToolContainer:
        if self._container is not None and not self._container.available:
            await self._container.close()
            self._container = None
        if self._container is None:
            self._container = await self._launch(self._installed_packages())
        return self._container

    async def install(self, packages: list[str]) -> list[str]:
        requested = _package_names(packages)
        async with self._changes:
            previous = self._installed_packages()
            wanted = sorted(set(previous) | set(requested))
            if wanted == previous:
                await self._ready()
                return wanted
            candidate = await self._launch(wanted)
            old = self._container
            history = self._history.copy()
            try:
                if old is not None and old.available:
                    jobs = await old.request("list")
                    while any(job["state"] == "running" for job in jobs):
                        await asyncio.sleep(0.25)
                        jobs = await old.request("list")
                    for job in jobs:
                        key = job["command_id"]
                        history[key] = await old.request("read", command_id=key)
                staging = self._manifest.with_name(f"packages-{uuid4().hex}.tmp")
                try:
                    staging.write_text(json.dumps(wanted) + "\n", encoding="utf-8")
                    staging.replace(self._manifest)
                finally:
                    staging.unlink(missing_ok=True)
                self._container = candidate
                self._history = dict(list(history.items())[-32:])
            except BaseException:
                await finish(candidate.close())
                raise
            if old is not None:
                await finish(old.close())
            return wanted

    async def start(
        self, argv: list[str], timeout_seconds: float, *, interactive: bool = True
    ) -> dict:
        if not argv or not 0 < timeout_seconds <= 600:
            raise ValueError("Supply argv and a timeout in (0, 600] seconds")
        async with self._changes:
            container = await self._ready()
            key = uuid4().hex
            try:
                return await container.request(
                    "start",
                    command_id=key,
                    argv=argv,
                    timeout_seconds=timeout_seconds,
                    interactive=interactive,
                )
            except asyncio.CancelledError:
                if container.available:
                    await finish(container.request("terminate", command_id=key))
                raise

    async def command(self, action: str, command_id: str, **fields) -> dict:
        if command_id in self._history:
            if action == "write":
                raise ValueError("Command has finished")
            return self._history[command_id]
        if self._container is None:
            raise ValueError("Unknown command ID")
        return await self._container.request(action, command_id=command_id, **fields)

    async def jobs(self) -> list[dict]:
        jobs = [
            {field: result[field] for field in ("command_id", "argv", "state")}
            for result in self._history.values()
        ]
        if self._container is not None and self._container.available:
            jobs.extend(await self._container.request("list"))
        return jobs

    async def skills(self, name: str | None) -> str | list[dict]:
        async with self._changes:
            container = await self._ready()
            return await container.request("skills", name=name)

    async def close(self) -> None:
        async with self._changes:
            if self._container is not None:
                await finish(self._container.close())
                self._container = None
