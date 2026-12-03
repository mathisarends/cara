import asyncio
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from time import monotonic
from uuid import UUID

from hueify import ConnectionStatus, Hueify
from hueify.models import (
    HueEvent,
    LightEvent,
    ResourceType,
    SceneEvent,
    SceneStatusValue,
)

from .models import LightChange
from .store import HistoryStore

logger = logging.getLogger(__name__)

# A room counts as settled once no light in it changed for this long, so a
# dimmer slider or a scene that switches lights one by one is one change.
_SETTLE = timedelta(seconds=3)
# Cara's speech feedback brightens lights by up to 8 points; smaller changes
# of the average brightness are not archived.
_BRIGHTNESS_STEP = 10
_RECALLED = (SceneStatusValue.STATIC, SceneStatusValue.DYNAMIC_PALETTE)


@dataclass(frozen=True, slots=True)
class _Lamp:
    room: str
    on: bool
    brightness: float | None


@dataclass(frozen=True, slots=True)
class _Scene:
    name: str
    room: str


@dataclass(frozen=True, slots=True)
class _PendingChange:
    # When the first change of this burst happened.
    started_at: datetime
    # When the latest change of this burst happened, as a monotonic time.
    last_change: float


class LightRecorder:
    """Archive how the lights of each room settle after a change.

    The bridge's event stream reports every light change. Changes of one room
    are combined until the room has settled, then archived when they differ
    from what the room last recorded: lights switched on or off, a clearly
    different brightness, or a recalled scene. Lights without a room are not
    recorded.
    """

    def __init__(
        self,
        history_store: HistoryStore,
        hue_bridge: Hueify,
        *,
        settle: timedelta = _SETTLE,
    ) -> None:
        self._history_store = history_store
        self._hue_bridge = hue_bridge
        self._settle_seconds = settle.total_seconds()
        self._lamps: dict[UUID, _Lamp] = {}
        self._scenes: dict[UUID, _Scene] = {}
        self._pending: dict[str, _PendingChange] = {}
        self._recalled_scenes: dict[str, str] = {}
        self._recorded: dict[str, LightChange] = {}

    async def run(self) -> None:
        """Record until cancelled, then close the bridge connection."""
        try:
            self._recorded = await self._history_store.latest_light_changes()
            self._hue_bridge.on(ResourceType.LIGHT, self._light_changed)
            self._hue_bridge.on(ResourceType.SCENE, self._scene_changed)
            self._hue_bridge.on(ResourceType.ROOM, self._topology_changed)
            self._hue_bridge.on_connection_change(self._connection_changed)
            await self._hue_bridge.start_stream()
            while True:
                await asyncio.sleep(self._settle_seconds / 3)
                await self._record_settled(monotonic())
        finally:
            await self._hue_bridge.close()

    async def _connection_changed(self, status: ConnectionStatus) -> None:
        if status.connected:
            # Changes while disconnected are recorded from the fresh state.
            await self._refresh()

    async def _topology_changed(self, event: HueEvent) -> None:
        await self._refresh()

    async def _refresh(self) -> None:
        try:
            lights, rooms, scenes = await asyncio.gather(
                self._hue_bridge.lights.list(),
                self._hue_bridge.rooms.list(),
                self._hue_bridge.scenes.list(),
            )
        except Exception:
            # The next reconnect or room event refreshes again; until then the
            # recorder keeps the state it knows.
            logger.exception("Could not read the Hue lights and rooms")
            return
        errors = [*lights.errors, *rooms.errors, *scenes.errors]
        if errors:
            logger.warning("Hue bridge reported errors: %s", errors)
            return
        room_names = {room.id: room.metadata.name for room in rooms.data}
        member_rooms: dict[UUID, str] = {}
        for room in rooms.data:
            for child in room.children:
                member_rooms[child.rid] = room.metadata.name
        lamps: dict[UUID, _Lamp] = {}
        for light in lights.data:
            # Room children are devices; a light belongs to its owning device.
            room = member_rooms.get(light.id) or member_rooms.get(light.owner.rid)
            if room is not None:
                lamps[light.id] = _Lamp(room, light.on.on, light.brightness)
        self._lamps = lamps
        self._scenes = {
            scene.id: _Scene(scene.metadata.name, room_names[scene.group.rid])
            for scene in scenes.data
            if scene.group.rid in room_names
        }
        now = monotonic()
        started_at = datetime.now().astimezone()
        for room in {lamp.room for lamp in lamps.values()}:
            self._pending[room] = _PendingChange(started_at, now - self._settle_seconds)

    async def _light_changed(self, event: LightEvent) -> None:
        lamp = self._lamps.get(event.id)
        if lamp is None:
            return
        on = event.is_on if event.is_on is not None else lamp.on
        brightness = (
            event.brightness if event.brightness is not None else (lamp.brightness)
        )
        self._lamps[event.id] = replace(lamp, on=on, brightness=brightness)
        self._mark_changed(lamp.room)

    async def _scene_changed(self, event: SceneEvent) -> None:
        scene = self._scenes.get(event.id)
        if scene is None or event.status is None:
            return
        if event.status.active in _RECALLED:
            self._recalled_scenes[scene.room] = scene.name
            self._mark_changed(scene.room)

    def _mark_changed(self, room: str) -> None:
        now = monotonic()
        pending = self._pending.get(room)
        if pending is None:
            started_at = datetime.now().astimezone()
            self._pending[room] = _PendingChange(started_at, now)
        else:
            self._pending[room] = replace(pending, last_change=now)

    async def _record_settled(self, now: float) -> None:
        settled = [
            room
            for room, pending in self._pending.items()
            if now - pending.last_change >= self._settle_seconds
        ]
        for room in settled:
            pending = self._pending.pop(room)
            scene = self._recalled_scenes.pop(room, None)
            change = self._room_state(room, pending.started_at, scene)
            if change is None or not _differs(self._recorded.get(room), change):
                continue
            try:
                await self._history_store.add_light_change(change)
            except Exception:
                # A failed write loses this change but must not stop recording.
                logger.exception("Could not archive the lights of %s", room)
                continue
            self._recorded[room] = change

    def _room_state(
        self, room: str, changed_at: datetime, scene: str | None
    ) -> LightChange | None:
        lamps = [lamp for lamp in self._lamps.values() if lamp.room == room]
        if not lamps:
            return None
        lit = [lamp for lamp in lamps if lamp.on]
        levels = [lamp.brightness for lamp in lit if lamp.brightness is not None]
        brightness = round(sum(levels) / len(levels)) if levels else None
        return LightChange(
            changed_at=changed_at,
            room=room,
            lights_on=len(lit),
            light_count=len(lamps),
            brightness=brightness,
            scene=scene,
        )


def _differs(previous: LightChange | None, change: LightChange) -> bool:
    if previous is None or change.scene is not None:
        return True
    if (previous.lights_on, previous.light_count) != (
        change.lights_on,
        change.light_count,
    ):
        return True
    if previous.brightness is None or change.brightness is None:
        return previous.brightness != change.brightness
    return abs(previous.brightness - change.brightness) >= _BRIGHTNESS_STEP
