import asyncio
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

from harnessed import Plugin, tool
from harnessed.errors import ConfigError
from harnessed.skills.files import read_skill
from harnessed.skills.values import SkillName
from harnessed.tools import ToolError


class SkillEdits(Plugin):
    """Edit the existing workspace skills and retain each replaced version."""

    def __init__(self, skills_directory: Path, versions_directory: Path) -> None:
        super().__init__()
        self._skills_directory = skills_directory.resolve()
        self._versions_directory = versions_directory
        self._read_versions: dict[str, bytes] = {}
        self._lock = asyncio.Lock()

    @tool(readonly=True, output_limit=None)
    async def read_instructions(self, name: SkillName) -> str:
        """Read a workspace SKILL.md, including the description used for discovery."""
        async with self._lock:
            path = self._path(name)
            content = await asyncio.to_thread(path.read_bytes)
            self._read_versions[name] = content
            return content.decode("utf-8")

    @tool
    async def edit_instructions(self, name: SkillName, old: str, new: str) -> str:
        """Replace one unique passage of a skill you have read. Empty new text removes it."""
        async with self._lock:
            return await asyncio.to_thread(self._edit, name, old, new)

    def _edit(self, name: str, old: str, new: str) -> str:
        path = self._path(name)
        original = self._read_versions.get(name)
        if original is None:
            raise ToolError("Read this skill before editing it.")
        text = original.decode("utf-8").replace("\r\n", "\n")
        old = old.replace("\r\n", "\n")
        if not old or text.count(old) != 1:
            raise ToolError("The old passage must occur exactly once.")
        updated = text.replace(old, new.replace("\r\n", "\n"), 1)
        if b"\r\n" in original:
            updated = updated.replace("\n", "\r\n")
        content = updated.encode("utf-8")
        with TemporaryDirectory(dir=path.parent) as temporary:
            directory = Path(temporary) / name
            directory.mkdir()
            replacement = directory / "SKILL.md"
            replacement.write_bytes(content)
            try:
                read_skill(directory)
            except ConfigError as error:
                raise ToolError(str(error)) from error
            if self._path(name).read_bytes() != original:
                raise ToolError("The skill changed since you read it. Read it again.")
            digest = hashlib.sha256(original).hexdigest()
            backup = self._versions_directory / name / f"{digest}.md"
            backup.parent.mkdir(parents=True, exist_ok=True)
            if not backup.exists():
                previous = Path(temporary) / "previous.md"
                previous.write_bytes(original)
                previous.replace(backup)
            if self._path(name).read_bytes() != original:
                raise ToolError("The skill changed since you read it. Read it again.")
            replacement.replace(path)
        self._read_versions[name] = content
        return f"Updated {name} ({len(content) - len(original):+d} bytes)."

    def _path(self, name: str) -> Path:
        path = self._skills_directory / name / "SKILL.md"
        if path.resolve() != path or not path.is_file():
            raise ToolError(f"Unknown editable workspace skill: {name}")
        return path
