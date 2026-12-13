import asyncio
import json
from pathlib import Path


class CodexThreads:
    """Remember which Codex thread each task session works in.

    Codex keeps the threads themselves, so a follow-up resumes the thread its
    task worked in before, also after a restart.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = asyncio.Lock()

    async def thread_id(self, session_id: str) -> str | None:
        async with self._lock:
            threads = await asyncio.to_thread(self._read)
        return threads.get(session_id)

    async def remember(self, session_id: str, thread_id: str) -> None:
        async with self._lock:
            threads = await asyncio.to_thread(self._read)
            threads[session_id] = thread_id
            await asyncio.to_thread(self._write, threads)

    def _read(self) -> dict[str, str]:
        if not self._path.is_file():
            return {}
        return json.loads(self._path.read_text(encoding="utf-8"))

    def _write(self, threads: dict[str, str]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        staging = self._path.with_name(f"{self._path.name}.tmp")
        staging.write_text(json.dumps(threads, indent=2), encoding="utf-8")
        staging.replace(self._path)
