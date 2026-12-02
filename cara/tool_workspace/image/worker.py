"""Container entry point. Its stdin and stdout carry one JSON request/reply per line."""

import asyncio
import json
import sys
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path

from harnessed.skills.files import read_skill
from harnessed.tools.workspace import LocalShell, ProcessState, ShellProcess


def _skills(name: str | None) -> str | list[dict]:
    # A workspace SKILL.md shadows the image's copy for both discovery and loading.
    folders = {
        path.parent.name: path.parent
        for root in (Path("/opt/cara/skills"), Path("/workspace/skills"))
        for path in root.glob("*/SKILL.md")
        if path.is_file()
    }
    if name is not None:
        if not name or Path(name).name != name or name in (".", ".."):
            raise ValueError("Provide the skill directory name")
        if name not in folders:
            raise ValueError(f"Unknown skill: {name}")
        _, body = read_skill(folders[name], body=True)
        if body is None or len(body.encode()) > 32_768:
            raise ValueError("SKILL.md must fit in 32 KiB")
        return body
    entries = []
    for skill_name, folder in sorted(folders.items()):
        try:
            info, _ = read_skill(folder)
            entries.append({"name": info.name, "description": info.description})
        except ValueError as error:
            entries.append({"name": skill_name, "error": str(error)})
    return entries


class _Commands:
    def __init__(self) -> None:
        self._shell = LocalShell(root="/workspace", max_output_bytes=16_384)
        self._jobs: dict[str, tuple[list[str], ShellProcess]] = {}

    async def dispatch(self, request: dict) -> dict | list | str:
        action = request["action"]
        if action == "skills":
            return _skills(request["name"])
        if action == "list":
            return [
                {"command_id": key, "argv": argv, "state": process.snapshot().state}
                for key, (argv, process) in self._jobs.items()
            ]
        key = request["command_id"]
        if action == "start":
            if len(self._jobs) >= 32:
                for old_key, (_, process) in self._jobs.items():
                    if process.snapshot().state != ProcessState.RUNNING:
                        del self._jobs[old_key]
                        break
                else:
                    raise ValueError(
                        "32 commands are running; finish one before starting another"
                    )
            argv = request["argv"]
            process = await self._shell.start(
                argv, cwd=Path("."), timeout_seconds=request["timeout_seconds"]
            )
            # Snapshots identify a command without echoing entire scripts or file contents.
            summary = [argument[:96] for argument in argv[:5]]
            if len(argv) > len(summary):
                summary.append("…")
            self._jobs[key] = (summary, process)
            if not request["interactive"]:
                # Short-lived commands may exit before stdin is attached.
                with suppress(BrokenPipeError, ConnectionResetError, ValueError):
                    await process.write("", eof=True)
        argv, process = self._jobs[key]
        if action == "write":
            async with asyncio.timeout(3):
                await process.write(request["text"], eof=request["eof"])
        elif action == "terminate":
            await process.terminate()
        elif action not in ("start", "read"):
            raise ValueError(f"Unknown action {action}")
        return {"command_id": key, "argv": argv, **asdict(process.snapshot())}


async def _main() -> None:
    for directory in ("skills", "scripts", "bin", ".home"):
        Path("/workspace", directory).mkdir(exist_ok=True)
    commands = _Commands()
    print('{"ready":true}', flush=True)
    while line := await asyncio.to_thread(sys.stdin.buffer.readline):
        try:
            request = json.loads(line)
            value = await commands.dispatch(request)
            reply = {"value": value}
        except (ValueError, KeyError, TypeError, OSError, RuntimeError) as error:
            reply = {"error": f"{type(error).__name__}: {error}"}
        encoded = json.dumps(reply)
        if len(encoded) > 250_000:
            encoded = '{"error":"Response too large. Request a single skill by name."}'
        print(encoded, flush=True)


if __name__ == "__main__":
    asyncio.run(_main())
