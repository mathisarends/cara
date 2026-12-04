import asyncio
import logging
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Annotated, Literal

from harnessed import SystemPrompt, hook, needs, tool
from harnessed.errors import ConfigError
from harnessed.hooks import ExecuteTool, Next, PrepareRequest
from harnessed.models import (
    AssistantMessage,
    Message,
    ModelRequest,
    SystemMessage,
    ToolResult,
    UserMessage,
)
from harnessed.plugins import Skills
from harnessed.skills import SkillCatalog, SkillEntry
from harnessed.skills.files import read_skill
from harnessed.skills.values import SkillName
from harnessed.tools import ToolError
from pydantic import Field

from cara.file_changes import changed_file, normalized_path

from .files import SKILL_FILE, SkillFiles

logger = logging.getLogger(__name__)

type SkillAction = Literal[
    "create", "edit", "patch", "delete", "write_file", "remove_file"
]
type SkillSource = Literal["workspace", "bundle"]

_INSTRUCTIONS = (
    "Your own skills live in skills/<name>/ in your workspace. Load the skill "
    "for a program before you run it. A loaded skill stays loaded for the rest "
    "of the conversation, shown as “Loaded skill <name>”, so do not load it "
    "again.\n\n"
    "Maintain your skills with skill_manage, never with the file tools. "
    "Create a skill when you worked out a procedure that will come up again, "
    "such as how a device, service or program behaves here. Patch a skill as "
    "soon as it proves wrong, incomplete or outdated, and prefer patch over "
    "rewriting it with edit. Read a file with read_skill_file before you patch "
    "it. Keep SKILL.md focused and put long references in files the skill "
    "reads on demand. Write skill instructions in English. Keep facts about "
    "this household, secrets and one-off details out of skills.\n\n"
    "Bundle skills are read-only. skills_list shows the current skills, "
    "including ones created during this conversation; load_skill finds a new "
    "skill from the next conversation on."
)
_DENIED = (
    "Skills change only through skill_manage, which checks them and keeps the "
    "previous version."
)
# SKILL.md is part of every request that loads it. Longer ones still work.
_FOCUSED_LENGTH = 10_000


@dataclass(frozen=True, slots=True)
class SkillListing:
    name: str
    description: str
    source: SkillSource
    # A skill created during this conversation loads from the next one on.
    loadable: bool


class WorkspaceSkills(Skills):
    """Cara's own skills: listed in her prompt, kept current, maintained by her.

    Each change goes through ``SkillFiles``, which checks it and keeps the
    previous version. The file tools refuse paths in the skills folder, so
    no change bypasses that. Instructions loaded earlier in a thread are
    refreshed from disk before every request, so a change applies at once.
    ``workspace`` must be the root that the file tools resolve paths against.
    """

    _catalog = needs(SkillCatalog)

    def __init__(self, skill_files: SkillFiles, workspace: Path) -> None:
        super().__init__(skill_files.skills_directory)
        self._skill_files = skill_files
        self._workspace = workspace
        self._lock = asyncio.Lock()

    def instructions(self) -> SystemPrompt:
        return SystemPrompt(_INSTRUCTIONS)

    @tool(readonly=True)
    async def skills_list(self) -> list[SkillListing]:
        """List every skill with its description, also ones created just now."""
        entries = self._catalog.entries
        return await asyncio.to_thread(self._listings, entries)

    @tool
    async def skill_manage(
        self,
        action: SkillAction,
        name: SkillName,
        *,
        content: Annotated[
            str | None, Field(description="The complete SKILL.md for create and edit.")
        ] = None,
        old_string: Annotated[
            str | None, Field(description="For patch: text that occurs exactly once.")
        ] = None,
        new_string: Annotated[
            str | None,
            Field(description="For patch: the replacement; empty removes old_string."),
        ] = None,
        file_path: Annotated[
            str | None,
            Field(
                description=(
                    "Path inside the skill folder for write_file and remove_file, "
                    "and for patch when it changes a file other than SKILL.md."
                )
            ),
        ] = None,
        file_content: Annotated[
            str | None, Field(description="For write_file: the file's complete text.")
        ] = None,
    ) -> str:
        """Create, change or delete one of your workspace skills.

        create adds a skill from a complete SKILL.md with name and description
        frontmatter. edit replaces SKILL.md, patch replaces one passage of a
        skill file, delete removes the skill. write_file adds or replaces a
        file the skill reads on demand, remove_file removes one.
        """
        entries = self._catalog.entries
        async with self._lock:
            if action == "create":
                return await asyncio.to_thread(
                    self._create, name, _required(content, "content"), entries
                )
            self._require_workspace_skill(name, entries)
            match action:
                case "edit":
                    text = _required(content, "content")
                    return await asyncio.to_thread(self._edit, name, text)
                case "patch":
                    old = _required(old_string, "old_string")
                    new = _required(new_string, "new_string")
                    path = SKILL_FILE if file_path is None else file_path
                    return await asyncio.to_thread(self._patch, name, path, old, new)
                case "delete":
                    await asyncio.to_thread(self._skill_files.delete, name)
                    return f"Deleted {name}. A copy of each file is kept."
                case "write_file":
                    path = _resource_path(_required(file_path, "file_path"))
                    text = _required(file_content, "file_content")
                    encoded = text.encode("utf-8")
                    await asyncio.to_thread(
                        self._skill_files.write, name, path, encoded
                    )
                    return f"Wrote {path} of {name}."
                case "remove_file":
                    path = _resource_path(_required(file_path, "file_path"))
                    await asyncio.to_thread(self._skill_files.remove, name, path)
                    return f"Removed {path} from {name}."
                case _:
                    raise ToolError(f"Unknown action {action}.")

    @hook(ExecuteTool)
    async def _protect(self, event: ExecuteTool, next_: Next[ToolResult]) -> ToolResult:
        path = changed_file(event, self._workspace)
        skills_directory = normalized_path(self._skill_files.skills_directory)
        if path is not None and path.is_relative_to(skills_directory):
            return ToolResult.denied(_DENIED)
        return await next_()

    @hook(PrepareRequest, priority=-10)
    async def _refresh(
        self, event: PrepareRequest, next_: Next[ModelRequest]
    ) -> ModelRequest:
        request = await next_()
        entries = self._catalog.entries
        return await asyncio.to_thread(self._refreshed, request, entries)

    def _create(self, name: str, content: str, entries: tuple[SkillEntry, ...]) -> str:
        # A workspace skill deleted during this conversation is still listed.
        if any(
            entry.info.name == name and not self._is_workspace_entry(entry)
            for entry in entries
        ):
            raise ToolError(f"A bundle skill is called {name}. Choose another name.")
        self._skill_files.create(name, content)
        return (
            f"Created {name}. load_skill finds it from the next conversation on; "
            "until then, follow the instructions you just wrote."
            + _length_advice(content)
        )

    def _edit(self, name: str, content: str) -> str:
        encoded = content.encode("utf-8")
        previous = self._skill_files.write(name, SKILL_FILE, encoded)
        change = len(encoded) - (0 if previous is None else len(previous))
        return f"Replaced SKILL.md of {name} ({change:+d} bytes)." + _length_advice(
            content
        )

    def _patch(self, name: str, file_path: str, old: str, new: str) -> str:
        original = self._skill_files.read(name, file_path)
        text = original.decode("utf-8").replace("\r\n", "\n")
        old = old.replace("\r\n", "\n")
        occurrences = text.count(old) if old else 0
        if occurrences != 1:
            raise ToolError(
                f"old_string must occur exactly once in {file_path}; it occurs "
                f"{occurrences} times. Read the file and quote a unique passage."
            )
        updated = text.replace(old, new.replace("\r\n", "\n"), 1)
        if b"\r\n" in original:
            updated = updated.replace("\n", "\r\n")
        self._skill_files.write(
            name, file_path, updated.encode("utf-8"), expected=original
        )
        return f"Patched {file_path} of {name}." + _length_advice(updated)

    def _require_workspace_skill(
        self, name: str, entries: tuple[SkillEntry, ...]
    ) -> None:
        if name in self._skill_files.names():
            return
        if any(entry.info.name == name for entry in entries):
            raise ToolError(f"{name} comes from a bundle and is read-only.")
        raise ToolError(f"There is no workspace skill called {name}. Use skills_list.")

    def _listings(self, entries: tuple[SkillEntry, ...]) -> list[SkillListing]:
        loadable = {entry.info.name for entry in entries}
        listings = []
        for name in self._skill_files.names():
            directory = self._skill_files.skills_directory / name
            try:
                info, _ = read_skill(directory)
            except ConfigError as error:
                description = f"Invalid: {error}"
            else:
                description = info.description
            listing = SkillListing(name, description, "workspace", name in loadable)
            listings.append(listing)
        workspace_names = {listing.name for listing in listings}
        for entry in entries:
            if (
                not self._is_workspace_entry(entry)
                and entry.info.name not in workspace_names
            ):
                listing = SkillListing(
                    entry.info.name, entry.info.description, "bundle", True
                )
                listings.append(listing)
        return listings

    def _refreshed(
        self, request: ModelRequest, entries: tuple[SkillEntry, ...]
    ) -> ModelRequest:
        messages = list(request.messages)
        retained = {
            m.id: i for i, m in enumerate(messages) if isinstance(m, UserMessage)
        }
        descriptions = []
        for entry in entries:
            if not self._is_workspace_entry(entry):
                continue
            name = entry.info.name
            directory = self._skill_files.skills_directory / name
            # A skill deleted during this conversation keeps its loaded text.
            if not (directory / SKILL_FILE).is_file():
                continue
            index = retained.get(f"skill:{name}")
            try:
                info, body = read_skill(directory, body=index is not None)
            except ConfigError:
                logger.warning("Cannot refresh workspace skill %s", name, exc_info=True)
                continue
            if body is not None and index is not None:
                messages[index] = UserMessage(
                    f"Loaded skill {name}:\n{body}", id=f"skill:{name}"
                )
            if info.description != entry.info.description:
                descriptions.append(f"{name}: {info.description}")
        notes = [
            message
            for message in messages
            if isinstance(message, UserMessage) and message.id.startswith("skill:")
        ]
        if descriptions:
            update = UserMessage(
                "Updated skill descriptions:\n" + "\n".join(descriptions)
            )
            notes.append(update)
        # Harnessed appends the loaded skills after the user's latest words, where
        # the model takes them for the last thing said and answers them. They go
        # before the running turn instead.
        moved = {id(note) for note in notes}
        conversation = [message for message in messages if id(message) not in moved]
        start = _turn_start(conversation)
        reordered = [*conversation[:start], *notes, *conversation[start:]]
        return replace(request, messages=tuple(reordered))

    def _is_workspace_entry(self, entry: SkillEntry) -> bool:
        directory = self._skill_files.skills_directory / entry.info.name
        return entry.directory == directory


def _turn_start(messages: list[Message]) -> int:
    """Where the running turn begins: after the last finished answer or the system prompt."""
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if isinstance(message, AssistantMessage) and not message.tool_calls:
            return index + 1
    for index, message in enumerate(messages):
        if not isinstance(message, SystemMessage):
            return index
    return len(messages)


def _required(value: str | None, field: str) -> str:
    if value is None:
        raise ToolError(f"This action needs {field}.")
    return value


def _resource_path(file_path: str) -> str:
    if file_path.replace("\\", "/").strip("/") == SKILL_FILE:
        raise ToolError("Change SKILL.md with edit or patch.")
    return file_path


def _length_advice(content: str) -> str:
    if len(content) <= _FOCUSED_LENGTH:
        return ""
    return (
        f" It is {len(content):,} characters long; move details into files the "
        "skill reads on demand."
    )
