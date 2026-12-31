from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from cara.conversations import CONVERSATIONS_DATABASE, ConversationStore
from cara.extras import Extra, require_extra
from cara.llms import SwitchableModel
from cara.settings import CaraSettings
from cara.situation import Situation
from cara.workspace import WorkspaceFiles

if TYPE_CHECKING:
    from cara.tracing import Tracing


@dataclass(frozen=True, slots=True)
class ConversationWorkspace:
    root: Path
    model: SwitchableModel
    conversation_store: ConversationStore
    files: WorkspaceFiles
    tracing: Tracing | None
    situation: Situation = field(default_factory=Situation)


def build_workspace(root: Path, settings: CaraSettings) -> ConversationWorkspace:
    llms = settings.llms
    model = SwitchableModel(
        llms.models,
        llms.default,
        service_tier=llms.service_tier,
        quota_fallbacks=llms.quota_fallbacks,
    )
    conversation_store = ConversationStore(root / CONVERSATIONS_DATABASE)
    files = WorkspaceFiles(root)
    tracing = None
    if settings.tracing.enabled:
        require_extra(Extra.TRACING, "tracing")
        from cara.tracing import Tracing

        tracing = Tracing(settings.tracing, root / "traces")
    return ConversationWorkspace(root, model, conversation_store, files, tracing)
