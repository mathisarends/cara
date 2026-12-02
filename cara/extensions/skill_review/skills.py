import asyncio
import logging
from dataclasses import replace
from pathlib import Path

from harnessed import hook, needs
from harnessed.errors import ConfigError
from harnessed.hooks import Next, PrepareRequest
from harnessed.models import ModelRequest, UserMessage
from harnessed.plugins import Skills
from harnessed.skills import SkillCatalog, SkillEntry
from harnessed.skills.files import read_skill

logger = logging.getLogger(__name__)


class WorkspaceSkills(Skills):
    """Keep retained skill instructions current in an open or restored thread."""

    _catalog = needs(SkillCatalog)

    def __init__(self, directory: Path, versions_directory: Path) -> None:
        super().__init__(directory)
        self._directory = directory.resolve()
        self._versions_directory = versions_directory

    @hook(PrepareRequest, priority=-10)
    async def _refresh(
        self, event: PrepareRequest, next_: Next[ModelRequest]
    ) -> ModelRequest:
        request = await next_()
        return await asyncio.to_thread(
            self._refresh_reviewed, request, self._catalog.entries
        )

    def _refresh_reviewed(
        self, request: ModelRequest, entries: tuple[SkillEntry, ...]
    ) -> ModelRequest:
        if not self._versions_directory.is_dir():
            return request
        messages = list(request.messages)
        retained = {
            m.id: i for i, m in enumerate(messages) if isinstance(m, UserMessage)
        }
        descriptions = []
        for entry in entries:
            name = entry.info.name
            directory = self._directory / name
            if (
                entry.directory != directory
                or not (self._versions_directory / name).is_dir()
            ):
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
        if descriptions:
            update = UserMessage(
                "Updated skill descriptions:\n" + "\n".join(descriptions)
            )
            messages.append(update)
        return replace(request, messages=tuple(messages))
