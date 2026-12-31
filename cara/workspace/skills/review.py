import asyncio
import contextlib
import json
import logging
import time
from pathlib import Path
from typing import Annotated

from harnessed import Plugin, PluginScope, needs
from pydantic import BaseModel, ConfigDict, Field

from cara.conversations import ConversationStore

from .reviewer import SkillReviewer

logger = logging.getLogger(__name__)


class SkillReviewSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    idle_delay_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = (
        120.0
    )


class SkillReview(Plugin):
    _conversation_store = needs(ConversationStore)

    def __init__(
        self,
        reviewer: SkillReviewer,
        settings: SkillReviewSettings,
        checkpoint_path: Path,
    ) -> None:
        super().__init__()
        self._reviewer = reviewer
        self._settings = settings
        self._checkpoint_path = checkpoint_path

    async def setup(self, scope: PluginScope) -> None:
        delay = self._settings.idle_delay_seconds
        if delay is None:
            return
        task = asyncio.create_task(self._run(delay), name="skill-review")

        async def stop() -> None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        scope.effect(stop)
        task.add_done_callback(_report_failure)

    async def _run(self, idle_delay_seconds: float) -> None:
        try:
            positions: dict[str, int] = json.loads(
                self._checkpoint_path.read_text(encoding="utf-8")
            )
        except FileNotFoundError:
            positions = {}
        retry_at: dict[str, float] = {}
        while True:
            activity = self._conversation_store.turn_activity
            conversations = await self._conversation_store.idle_conversations()
            pending = [
                (
                    max(
                        conversation.completed_at + idle_delay_seconds,
                        retry_at.get(conversation.conversation_id, 0),
                    ),
                    conversation,
                )
                for conversation in conversations
                if conversation.through
                > positions.get(conversation.conversation_id, -1)
            ]
            if activity.is_set():
                continue
            if not pending:
                await activity.wait()
                continue
            due, conversation = min(pending, key=lambda item: item[0])
            wait_seconds = due - time.time()
            if wait_seconds > 0:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(activity.wait(), timeout=wait_seconds)
                continue
            try:
                await self._reviewer.review(
                    conversation, after=positions.get(conversation.conversation_id, -1)
                )
                updated = {
                    **positions,
                    conversation.conversation_id: conversation.through,
                }
                _save_positions(self._checkpoint_path, updated)
                positions = updated
                retry_at.pop(conversation.conversation_id, None)
            except Exception:
                logger.exception(
                    "Skill review failed for conversation %s",
                    conversation.conversation_id,
                )
                retry_at[conversation.conversation_id] = time.time() + max(
                    idle_delay_seconds, 60.0
                )


def _save_positions(path: Path, positions: dict[str, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(positions), encoding="utf-8")
    temporary.replace(path)


def _report_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.error("Skill review stopped", exc_info=error)
