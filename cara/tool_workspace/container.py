import asyncio
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from harnessed.integrations.sandbox.process import WorkerProcess, finish, run_process


async def build_image(packages: list[str]) -> str:
    context = Path(__file__).with_name("image")
    digest = hashlib.sha256(json.dumps(packages).encode())
    inputs = [context / "Dockerfile", context / "worker.py"]
    inputs.extend(
        sorted(path for path in (context / "skills").rglob("*") if path.is_file())
    )
    for path in inputs:
        digest.update(path.relative_to(context).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    tag = "cara-tools:" + digest.hexdigest()
    existing = await run_process(
        ["docker", "image", "ls", "--no-trunc", "--quiet", tag], timeout_seconds=20
    )
    if existing.returncode:
        raise RuntimeError(existing.stderr.decode(errors="replace")[-8000:])
    if existing.stdout.strip():
        return existing.stdout.decode().strip()
    result = await run_process(
        [
            "docker",
            "build",
            "--quiet",
            "--tag",
            tag,
            "--build-arg",
            "PACKAGES=" + " ".join(packages),
            str(context),
        ],
        timeout_seconds=540,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace")[-8000:])
    return result.stdout.decode().strip()


class ToolContainer:
    def __init__(self) -> None:
        self._name = "cara-tools-" + uuid4().hex
        self._worker = WorkerProcess()
        self._broken = False

    @property
    def available(self) -> bool:
        process = self._worker.process
        return not self._broken and process is not None and process.returncode is None

    async def start(self, image: str, workspace: Path) -> None:
        user = (
            f"{os.getuid()}:{os.getgid()}"
            if os.name == "posix" and os.getuid()
            else "1000:1000"
        )
        argv = [
            "docker",
            "run",
            "--rm",
            "-i",
            "--init",
            "--name",
            self._name,
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=128",
            "--memory=512m",
            "--cpus=1",
            "--tmpfs=/tmp:size=64m",
            "--user",
            user,
            "--volume",
            f"{workspace}:/workspace",
            image,
        ]
        await self._worker.start(argv, timeout_seconds=30, maximum=256_000)

    async def request(self, action: str, **fields):
        if not self.available:
            raise RuntimeError(
                "The tool container disconnected; its commands cannot be resumed"
            )
        payload = json.dumps({"action": action, **fields}).encode()
        # A cancelled voice turn must still consume its reply before the next request.
        exchange = asyncio.create_task(
            self._worker.request(payload, timeout_seconds=10, maximum=256_000)
        )
        try:
            result = await asyncio.shield(exchange)
        except asyncio.CancelledError:
            await finish(asyncio.gather(exchange, return_exceptions=True))
            if exchange.cancelled() or exchange.exception() is not None:
                self._broken = True
            raise
        except Exception:
            self._broken = True
            raise
        try:
            reply = json.loads(result.stdout)
        except ValueError:
            self._broken = True
            raise RuntimeError(
                "The tool container returned an invalid response"
            ) from None
        if "error" in reply:
            raise ValueError(reply["error"])
        return reply["value"]

    async def close(self) -> None:
        try:
            result = await run_process(
                ["docker", "rm", "--force", self._name], timeout_seconds=20
            )
            error = result.stderr.decode(errors="replace")
            if result.returncode and not any(
                detail in error
                for detail in (
                    "No such container",
                    "removal of container " + self._name + " is already in progress",
                )
            ):
                raise RuntimeError(error)
        finally:
            await self._worker.aclose()
