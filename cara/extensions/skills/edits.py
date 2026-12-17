import asyncio

from harnessed import Plugin, tool
from harnessed.skills.values import SkillName
from harnessed.tools import ToolError

from .files import SKILL_FILE, SkillFiles


class SkillEdits(Plugin):
    """Edit the existing workspace skills and retain each replaced version."""

    def __init__(self, skill_files: SkillFiles) -> None:
        super().__init__()
        self._skill_files = skill_files
        self._read_versions: dict[str, bytes] = {}
        self._lock = asyncio.Lock()

    @tool(
        description="Read a workspace SKILL.md, including the description used for discovery.",
        readonly=True,
        output_limit=None,
    )
    async def read_instructions(self, name: SkillName) -> str:
        async with self._lock:
            content = await asyncio.to_thread(self._skill_files.read, name)
            self._read_versions[name] = content
            return content.decode("utf-8")

    @tool(
        description="Replace one unique passage of a skill you have read. Empty new text removes it."
    )
    async def edit_instructions(self, name: SkillName, old: str, new: str) -> str:
        async with self._lock:
            return await asyncio.to_thread(self._edit, name, old, new)

    def _edit(self, name: str, old: str, new: str) -> str:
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
        self._skill_files.write(name, SKILL_FILE, content, expected=original)
        self._read_versions[name] = content
        return f"Updated {name} ({len(content) - len(original):+d} bytes)."
