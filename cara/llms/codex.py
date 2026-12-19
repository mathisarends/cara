import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from pydantic import JsonValue
from pydantic_ai.providers.openai_codex import (
    OpenAICodexCredentials,
    OpenAICodexCredentialSource,
)


def codex_auth_path() -> Path:
    codex_home = os.getenv("CODEX_HOME")
    directory = Path(codex_home) if codex_home else Path.home() / ".codex"
    return directory / "auth.json"


class CodexCliCredentials(OpenAICodexCredentialSource):
    def __init__(self, auth_path: Path) -> None:
        self._auth_path = auth_path

    async def load(self) -> OpenAICodexCredentials:
        auth = await asyncio.to_thread(self._read)
        return OpenAICodexCredentials.from_codex_cli_auth(auth)

    async def save(self, credentials: OpenAICodexCredentials) -> None:
        await asyncio.to_thread(self._write, credentials)

    def _read(self) -> dict[str, JsonValue]:
        return json.loads(self._auth_path.read_text(encoding="utf-8"))

    def _write(self, credentials: OpenAICodexCredentials) -> None:
        auth = self._read()
        stored_tokens = auth.get("tokens")
        tokens = stored_tokens if isinstance(stored_tokens, dict) else {}
        tokens["access_token"] = credentials.access_token
        tokens["refresh_token"] = credentials.refresh_token
        tokens["account_id"] = credentials.account_id
        auth["tokens"] = tokens
        auth["last_refresh"] = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        staging = self._auth_path.with_name(f"{self._auth_path.name}.cara.tmp")
        staging.write_text(json.dumps(auth, indent=2), encoding="utf-8")
        staging.replace(self._auth_path)
