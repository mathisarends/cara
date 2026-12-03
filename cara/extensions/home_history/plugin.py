import asyncio
import logging
from collections.abc import Coroutine
from datetime import datetime, timedelta
from typing import Annotated, Any

from harnessed import Plugin, PluginScope, SystemPrompt, tool
from harnessed.tools import ToolError
from hueify import Hueify, MissingCredentialsError
from pydantic import Field

from .lights import LightRecorder
from .listening import ListeningRecorder
from .models import LightChange, ListeningProfile, Play, RoomLighting
from .profiles import lighting_profile, listening_profile
from .settings import HistorySettings
from .store import HistoryStore

logger = logging.getLogger(__name__)

_INSTRUCTIONS = (
    "You keep an archive of the tracks the user played on Spotify and of how "
    "the Hue lights in each room changed. Use listening_history and "
    "light_history for questions such as what played yesterday evening or "
    "when the kitchen light went off. Use listening_profile and "
    "lighting_profile to learn the user's taste and daily rhythm; note a "
    "lasting habit you find there in USER.md, marked (inferred). The archive "
    "only covers the time you were running, and Spotify only counts tracks "
    "played for at least 30 seconds, without podcasts."
)
_DEFAULT_PROFILE_DAYS = 30


class HomeHistory(Plugin):
    """Archive Spotify plays and light changes for as long as Cara runs."""

    def __init__(self, history_store: HistoryStore, settings: HistorySettings) -> None:
        super().__init__()
        self._history_store = history_store
        self._settings = settings

    async def setup(self, scope: PluginScope) -> None:
        await scope.enter(self._history_store)
        recorders: list[Coroutine[Any, Any, None]] = []
        poll_interval = self._settings.spotify_poll_interval
        if poll_interval is not None:
            listening = ListeningRecorder(self._history_store, poll_interval)
            recorders.append(listening.run())
        if self._settings.lights:
            try:
                hue_bridge = Hueify()
            except MissingCredentialsError:
                logger.warning(
                    "Not archiving lights without HUE_BRIDGE_IP and HUE_APP_KEY"
                )
            else:
                lights = LightRecorder(self._history_store, hue_bridge)
                recorders.append(lights.run())
        for recorder in recorders:
            task = asyncio.create_task(recorder, name="home-history")
            task.add_done_callback(_report_failure)
            scope.effect(lambda task=task: _stop(task))


class HistoryTools(Plugin):
    """Let Cara look up the archived plays and light changes."""

    def __init__(self, history_store: HistoryStore) -> None:
        super().__init__()
        self._history_store = history_store

    def instructions(self) -> SystemPrompt:
        return SystemPrompt(_INSTRUCTIONS)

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
        return await self._history_store.plays(
            since=_parse_time(since), until=_parse_time(until), limit=limit
        )

    @tool(readonly=True)
    async def listening_profile(
        self, days: Annotated[int, Field(ge=1, le=365)] = _DEFAULT_PROFILE_DAYS
    ) -> ListeningProfile:
        """Summarize the top artists, tracks and playlists of the last days and
        when the user listens to music."""
        since = _now() - timedelta(days=days)
        plays = await self._history_store.plays(since=since)
        return listening_profile(plays, since)

    @tool(readonly=True)
    async def light_history(
        self,
        since: str | None = None,
        until: str | None = None,
        room: str | None = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 25,
    ) -> list[LightChange]:
        """List how the lights changed, most recent first, optionally in one room.

        Each entry is the state a room settled in: how many of its lights were
        on, their average brightness, and a scene that was recalled. since and
        until are ISO 8601 dates and times; without an offset they are the
        device's local time.
        """
        return await self._history_store.light_changes(
            since=_parse_time(since), until=_parse_time(until), room=room, limit=limit
        )

    @tool(readonly=True)
    async def lighting_profile(
        self, days: Annotated[int, Field(ge=1, le=365)] = _DEFAULT_PROFILE_DAYS
    ) -> list[RoomLighting]:
        """Summarize per room when the lights usually go on and off, how bright
        they are and which scenes the user recalls."""
        since = _now() - timedelta(days=days)
        changes = await self._history_store.light_changes(since=since)
        return lighting_profile(changes)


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
        logger.error("Home history recording stopped", exc_info=error)
