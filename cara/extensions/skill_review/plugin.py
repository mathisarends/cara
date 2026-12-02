import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Annotated

from harnessed import Plugin, PluginScope
from pydantic import BaseModel, ConfigDict, Field

from cara.extensions.skill_review.reviewer import SkillReviewer
from cara.threads.store import ThreadStore

logger = logging.getLogger(__name__)


class SkillReviewSettings(BaseModel):
    """Seconds of conversation inactivity before a review. Null disables reviews."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    idle_delay_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = (
        120.0
    )


class SkillReview(Plugin):
    """Review completed turns after a pause, independently of the live session."""

    def __init__(
        self,
        reviewer: SkillReviewer,
        thread_store: ThreadStore,
        settings: SkillReviewSettings,
        checkpoint_path: Path,
    ) -> None:
        super().__init__()
        self._reviewer = reviewer
        self._thread_store = thread_store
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
            activity = self._thread_store.turn_activity
            threads = await self._thread_store.idle_threads()
            pending = [
                (
                    max(
                        thread.completed_at + idle_delay_seconds,
                        retry_at.get(thread.thread_id, 0),
                    ),
                    thread,
                )
                for thread in threads
                if thread.through > positions.get(thread.thread_id, -1)
            ]
            if activity.is_set():
                continue
            if not pending:
                await activity.wait()
                continue
            due, thread = min(pending, key=lambda item: item[0])
            wait_seconds = due - time.time()
            if wait_seconds > 0:
                try:
                    await asyncio.wait_for(activity.wait(), timeout=wait_seconds)
                except TimeoutError:
                    pass
                continue
            try:
                await self._reviewer.review(
                    thread, after=positions.get(thread.thread_id, -1)
                )
                updated = {**positions, thread.thread_id: thread.through}
                _save_positions(self._checkpoint_path, updated)
                positions = updated
                retry_at.pop(thread.thread_id, None)
            except Exception:
                # Model/provider, workspace and checkpoint failures leave this batch pending.
                logger.exception("Skill review failed for thread %s", thread.thread_id)
                retry_at[thread.thread_id] = time.time() + max(idle_delay_seconds, 60.0)


def _save_positions(path: Path, positions: dict[str, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(positions), encoding="utf-8")
    temporary.replace(path)


def _report_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.error("Skill review stopped", exc_info=error)
