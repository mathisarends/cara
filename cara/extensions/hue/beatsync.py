import asyncio
from collections.abc import Awaitable, Callable
from typing import Annotated, Literal

import httpx2
from harnessed import Plugin, ToolError, tool
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    field_validator,
)

_HTTP_TIMEOUT_SECONDS = 8

type _AreaName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
type _Percent = Annotated[float, Field(ge=0, le=100)]


class BeatSyncSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: HttpUrl = HttpUrl("http://127.0.0.1:8765")

    @field_validator("url")
    @classmethod
    def _check_url(cls, url: HttpUrl) -> HttpUrl:
        if any((url.username, url.password, url.query, url.fragment)):
            raise ValueError(
                "Use a BeatSync base URL without credentials, query or fragment"
            )
        return url


class _Status(BaseModel):
    running: bool
    area: str | None


class _Area(BaseModel):
    name: str
    active: bool
    channels: int


_areas_adapter = TypeAdapter(list[_Area])


class HueBeatSync:
    def __init__(self, settings: BeatSyncSettings) -> None:
        self._url = str(settings.url)
        self._switch = asyncio.Lock()
        self._clear_ambient: Callable[[], Awaitable[None]] | None = None

    def bind_ambient(self, clear: Callable[[], Awaitable[None]] | None) -> None:
        self._clear_ambient = clear

    @property
    def switching(self) -> bool:
        return self._switch.locked()

    async def start(self, body: dict[str, object]) -> _Status:
        async with self._switch:
            if self._clear_ambient is not None:
                await self._clear_ambient()
            response = await self._request("POST", "start", body)
            return _status(response)

    async def stop(self, area: str | None) -> _Status:
        async with self._switch:
            current = await self._read_status()
            if not current.running:
                return current
            if area is not None and not _matches(current.area, area):
                raise ToolError(
                    f"BeatSync is running in {current.area!r}. Left it running."
                )
            response = await self._request("POST", "stop")
            return _status(response)

    async def status(self) -> _Status:
        async with self._switch:
            return await self._read_status()

    async def areas(self) -> list[_Area]:
        response = await self._request("GET", "areas")
        try:
            return _areas_adapter.validate_json(response.content)
        except ValidationError as error:
            raise ToolError("Invalid BeatSync area list.") from error

    async def _read_status(self) -> _Status:
        response = await self._request("GET", "status")
        return _status(response)

    async def _request(
        self, method: str, path: str, body: dict[str, object] | None = None
    ) -> httpx2.Response:
        try:
            async with httpx2.AsyncClient(
                base_url=self._url, timeout=_HTTP_TIMEOUT_SECONDS, trust_env=False
            ) as beat_sync_client:
                response = await beat_sync_client.request(method, path, json=body)
        except httpx2.HTTPError as error:
            raise ToolError(
                "Could not reach hue-beatsync. Check the server and its URL. "
                "Check hue_music_sync_status before retrying a change."
            ) from error
        if not response.is_success:
            try:
                payload = response.json()
            except ValueError:
                payload = None
            detail = payload.get("detail") if isinstance(payload, dict) else None
            reason = detail if isinstance(detail, str) else response.reason_phrase
            raise ToolError(
                f"BeatSync {path} failed ({response.status_code}): {reason}"
            )
        return response


class BeatSyncTools(Plugin):
    def __init__(self, beat_sync: HueBeatSync) -> None:
        super().__init__()
        self._beat_sync = beat_sync

    def instructions(self) -> str:
        return (
            "Use start_hue_music_sync for beat-reactive lights when requested or "
            "when the user has a standing preference for them. For music with "
            "lights, start playback with the Spotify or Sonos skill first and "
            "sync only after playback succeeds. Leave existing playback alone "
            "when the user only wants lights. BeatSync listens to its own audio "
            "input. Use the target room's hue_area, never infer it from hue_room. "
            "For an unmapped room, use list_hue_music_areas and ask if unclear. "
            "When stopping music you synced, stop its sync in the same area. "
            "Report playback and lighting failures separately."
        )

    @tool(
        description="List Hue Entertainment areas by name, channel count and "
        "active stream flag.",
        readonly=True,
    )
    async def list_hue_music_areas(self) -> list[_Area]:
        return await self._beat_sync.areas()

    @tool(
        description="Check whether BeatSync is running and in which Hue "
        "Entertainment area.",
        readonly=True,
    )
    async def hue_music_sync_status(self) -> _Status:
        return await self._beat_sync.status()

    @tool(
        description=(
            "Sync Hue lights to live music until stopped. Omit area to use the "
            "server default. Pulse follows the bass, sweep sends waves across "
            "lamps, spectrum maps bass to treble. Brightness caps the light, "
            "intensity controls how strongly it reacts (both 0-100). Omitted "
            "settings keep server defaults. Only one stream can run. Check "
            "status before a requested change, then stop and start in order. "
            "Never displace an unrelated stream."
        )
    )
    async def start_hue_music_sync(
        self,
        area: _AreaName | None = None,
        mode: Literal["pulse", "sweep", "spectrum"] | None = None,
        brightness: _Percent | None = None,
        *,
        intensity: _Percent | None = None,
    ) -> _Status:
        visual = {"mode": mode, "brightness": brightness, "intensity": intensity}
        overrides = {key: value for key, value in visual.items() if value is not None}
        body: dict[str, object] = {}
        if area is not None:
            body["area"] = area
        if overrides:
            body["visual"] = overrides
        return await self._beat_sync.start(body)

    @tool(
        description=(
            "Stop only the BeatSync lights. Pass the area name when targeting "
            "a particular room so a different area's stream keeps running."
        )
    )
    async def stop_hue_music_sync(self, area: _AreaName | None = None) -> _Status:
        return await self._beat_sync.stop(area)


def _matches(current: str | None, requested: str) -> bool:
    return current is not None and current.casefold() == requested.casefold()


def _status(response: httpx2.Response) -> _Status:
    try:
        return _Status.model_validate_json(response.content)
    except ValidationError as error:
        raise ToolError(
            "Invalid BeatSync status. Check hue_music_sync_status."
        ) from error
