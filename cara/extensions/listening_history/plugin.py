import asyncio
import logging
from datetime import datetime, timedelta
from typing import Annotated

from harnessed import Plugin, PluginScope, needs, tool
from harnessed.tools import ToolError
from pydantic import Field

from .models import ListeningProfile, Play
from .profiles import listening_profile
from .settings import ListeningSettings
from .store import ListeningStore

logger = logging.getLogger(__name__)

_INSTRUCTIONS = (
    "You keep an archive of the tracks the user played on Spotify. Use "
    "listening_history for questions such as what played yesterday evening. "
    "Use listening_profile to learn the user's taste and when they listen to "
    "music; note a lasting habit you find there in USER.md, marked (inferred). "
    "The archive only covers the time you were running, and Spotify only "
    "counts tracks played for at least 30 seconds, without podcasts."
)
_DEFAULT_PROFILE_DAYS = 30


class ListeningHistory(Plugin):
    """Archive the user's Spotify plays for as long as Cara runs.

    It provides the ``ListeningStore`` to the tools that look the plays up.
    """

    def __init__(
        self, listening_store: ListeningStore, settings: ListeningSettings
    ) -> None:
        super().__init__()
        self._listening_store = listening_store
        self._settings = settings

    async def setup(self, scope: PluginScope) -> None:
        await scope.enter(self._listening_store)
        scope.provide(ListeningStore, self._listening_store)
        poll_interval = self._settings.spotify_poll_interval
        if poll_interval is None:
            return
        # Fetching plays needs the "spotify" extra; the archive works without it.
        from .listening import ListeningRecorder

        recorder = ListeningRecorder(self._listening_store, poll_interval)
        task = asyncio.create_task(recorder.run(), name="listening-history")
        task.add_done_callback(_report_failure)
        scope.effect(lambda: _stop(task))


class ListeningTools(Plugin):
    """Let Cara look up and summarize the archived plays."""

    _listening_store = needs(ListeningStore)

    def instructions(self) -> str:
        return _INSTRUCTIONS

    @tool(readonly=True)
    async def listening_history(
        self,
        since: str | None = None,
        until: str | None = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 25,
    ) -> list[Play]:
        """List the tracks the user played, most recent first.

        since and until are ISO 8601 dates and times such as 2026-12-03T18:00;
        without an offset they are the device's local time.
        """
        return await self._listening_store.plays(
            since=_parse_time(since), until=_parse_time(until), limit=limit
        )

    @tool(readonly=True)
    async def listening_profile(
        self, days: Annotated[int, Field(ge=1, le=365)] = _DEFAULT_PROFILE_DAYS
    ) -> ListeningProfile:
        """Summarize the top artists, tracks and playlists of the last days and
        when the user listens to music."""
        since = _now() - timedelta(days=days)
        plays = await self._listening_store.plays(since=since)
        return listening_profile(plays, since)


def _parse_time(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as error:
        raise ToolError(f"{value!r} is not an ISO 8601 date and time") from error
    # A naive time is the device's local time.
    return moment.astimezone()


def _now() -> datetime:
    return datetime.now().astimezone()


async def _stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _report_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.error("Listening history stopped", exc_info=error)
