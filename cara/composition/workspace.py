from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from cara.extras import Extra, require_extra
from cara.listening_history import ListeningStore
from cara.llms import SwitchableModel
from cara.settings import CaraSettings
from cara.situation import Situation
from cara.threads import CONVERSATIONS_DATABASE, ThreadStore
from cara.workspace import WorkspaceFiles

if TYPE_CHECKING:
    from cara.tracing import Tracing


@dataclass(frozen=True, slots=True)
class ConversationWorkspace:
    root: Path
    model: SwitchableModel
    threads: ThreadStore
    files: WorkspaceFiles
    tracing: Tracing | None
    listening_store: ListeningStore
    situation: Situation = field(default_factory=Situation)


def build_workspace(root: Path, settings: CaraSettings) -> ConversationWorkspace:
    llms = settings.llms
    model = SwitchableModel(llms.models, llms.default, service_tier=llms.service_tier)
    threads = ThreadStore(root / CONVERSATIONS_DATABASE)
    files = WorkspaceFiles(root)
    tracing = None
    if settings.tracing.enabled:
        require_extra(Extra.TRACING, "tracing")
        from cara.tracing import Tracing

        tracing = Tracing(settings.tracing, root / "traces")
    listening_store = ListeningStore(root / "listening.sqlite3")
    return ConversationWorkspace(root, model, threads, files, tracing, listening_store)
