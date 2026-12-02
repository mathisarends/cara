import asyncio
import json
import logging
from datetime import datetime, time, timedelta
from pathlib import Path

from harnessed import Plugin, PluginScope

from cara.extensions.memory.dreamer import Dreamer, MemoryEditedError
from cara.extensions.memory.settings import DreamingSettings

logger = logging.getLogger(__name__)

# The first dream covers this much of the history before it.
_FIRST_LOOKBACK = timedelta(days=1)
# The wait also wakes at this interval, so a changed system clock or a
# resumed machine delays a dream by at most this long.
_MAX_SLEEP_SECONDS = 60.0


class Dreaming(Plugin):
    """Let Cara dream once a night for as long as the agent runs.

    Each dream covers the threads since the last dream that succeeded, which
    ``checkpoint_path`` records. A failed dream is retried the next night.
    """

    def __init__(
        self, dreamer: Dreamer, settings: DreamingSettings, checkpoint_path: Path
    ) -> None:
        super().__init__()
        self._dreamer = dreamer
        self._settings = settings
        self._checkpoint_path = checkpoint_path

    async def setup(self, scope: PluginScope) -> None:
        dreams_at = self._settings.dreams_at
        if dreams_at is None:
            return
        task = asyncio.create_task(self._dream_nightly(dreams_at), name="dreaming")
        task.add_done_callback(_report_failure)
        scope.effect(lambda: _stop(task))

    async def _dream_nightly(self, dreams_at: time) -> None:
        last_attempt: datetime | None = None
        while True:
            dreamed_until = _read_checkpoint(self._checkpoint_path)
            due_at = next_dream_at(dreams_at, dreamed_until, last_attempt, _now())
            await _sleep_until(due_at)
            until = _now()
            last_attempt = until
            since = dreamed_until or until - _FIRST_LOOKBACK
            try:
                changes = await self._dreamer.dream(since, until)
            except MemoryEditedError as error:
                logger.info("Dreaming again tomorrow: %s", error)
                continue
            except Exception:
                logger.exception("Dreaming failed; trying again tomorrow")
                continue
            _write_checkpoint(self._checkpoint_path, until)
            logger.info("Dreamed %d memory changes", len(changes))


def next_dream_at(  # smelt: ignore[visibility/test-only-public-function] -- the nightly schedule is a domain rule tested directly.
    dreams_at: time,
    dreamed_until: datetime | None,
    last_attempt: datetime | None,
    now: datetime,
) -> datetime:
    """When the next dream is due; a night missed since the last one is due now.

    Without a previous dream or attempt, the next one waits for ``dreams_at``.
    """
    previous = max(
        (moment for moment in (dreamed_until, last_attempt) if moment is not None),
        default=now,
    )
    local = previous.astimezone(now.tzinfo)
    due_at = datetime.combine(local.date(), dreams_at, tzinfo=now.tzinfo)
    if due_at <= local:
        due_at += timedelta(days=1)
    return due_at


async def _sleep_until(due_at: datetime) -> None:
    while (remaining := (due_at - _now()).total_seconds()) > 0:
        await asyncio.sleep(min(remaining, _MAX_SLEEP_SECONDS))


def _read_checkpoint(path: Path) -> datetime | None:
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    return datetime.fromisoformat(json.loads(content)["dreamed_until"])


def _write_checkpoint(path: Path, dreamed_until: datetime) -> None:
    content = json.dumps({"dreamed_until": dreamed_until.isoformat()})
    path.write_text(content, encoding="utf-8")


def _now() -> datetime:
    return datetime.now().astimezone()


async def _stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _report_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.error("Dreaming stopped", exc_info=error)
