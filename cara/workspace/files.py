from pathlib import Path

from harnessed import Plugin
from harnessed.models import Model
from harnessed.plugins import (
    FileTools,
    Introspection,
    LocalWorkspace,
    ShellTools,
    ToolOutputPreview,
)

from cara.conversations import ConversationStore

from .bundles import BundleLibrary, Bundles
from .file_guard import ReadBeforeOverwrite
from .memory import Dreamer, Dreaming, DreamingSettings, MemoryNotes, MemoryTool
from .skills import (
    SkillFiles,
    SkillReview,
    SkillReviewer,
    SkillReviewSettings,
    WorkspaceSkills,
)


class WorkspaceFiles:
    def __init__(self, root: Path) -> None:
        self._root = root
        skills = root / "skills"
        skills.mkdir(parents=True, exist_ok=True)
        bundles = root / "bundles"
        bundles.mkdir(exist_ok=True)
        self._notes = MemoryNotes(root)
        self._skills = SkillFiles(skills, root / "skill-review" / "versions")
        self._bundles = BundleLibrary(bundles, root / "bundles.yaml")

    def tools(self) -> tuple[Plugin, ...]:
        return (
            LocalWorkspace(root=self._root),
            FileTools(),
            ReadBeforeOverwrite(),
            ShellTools(),
            ToolOutputPreview(),
            Introspection(),
            WorkspaceSkills(self._skills, self._root),
            Bundles(self._bundles),
            MemoryTool(self._notes),
        )

    def maintenance(
        self,
        model: Model,
        conversation_store: ConversationStore,
        *,
        dreaming: DreamingSettings,
        skill_review: SkillReviewSettings,
    ) -> tuple[Dreaming, SkillReview]:
        dreamer = Dreamer(conversation_store, model, self._notes, self._root)
        reviewer = SkillReviewer(model, conversation_store, self._skills)
        return (
            Dreaming(dreamer, dreaming, self._root / "dreaming.json"),
            SkillReview(
                reviewer, skill_review, self._root / "skill-review" / "positions.json"
            ),
        )
