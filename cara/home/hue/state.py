import asyncio
import logging
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, replace
from time import monotonic
from typing import Protocol
from uuid import UUID

from hueify import EventOverflowError, Hue
from hueify.clip import models as m

from .actions import lookup_key, select_resource
from .rules import Ambient, TargetKind

logger = logging.getLogger(__name__)

_REFRESH_RETRY_SECONDS = 2
_EVENT_ENVELOPE = {"type", "id", "id_v1", "operation", "creationtime"}


@dataclass(frozen=True, slots=True)
class _Overlay:
    baseline: float
    last: float
    changed_at: float
    confirmed: bool = False


@dataclass(frozen=True, slots=True)
class BrightnessWrite:
    brightness: float
    changed_at: float


class RoomLightChanged(Protocol):
    def __call__(self, room: str, *, on: bool) -> None: ...


@dataclass(frozen=True, slots=True)
class RoomObserver:
    selectors: Mapping[str, str]
    changed: RoomLightChanged


class _Echoes:
    def __init__(self) -> None:
        self._recent: deque[BrightnessWrite] = deque(maxlen=32)

    def record(self, now: float, brightness: float) -> None:
        write = BrightnessWrite(brightness, now)
        self._recent.append(write)

    def consume(self, value: float, now: float) -> bool:
        while self._recent and now - self._recent[0].changed_at >= 3:
            self._recent.popleft()
        for index, write in enumerate(self._recent):
            if abs(write.brightness - value) < 0.5:
                for _ in range(index + 1):
                    self._recent.popleft()
                return True
        return False


class HueState:
    def __init__(
        self,
        hue_bridge: Hue,
        changed: asyncio.Event,
        room_observer: RoomObserver | None = None,
    ) -> None:
        self._hue_bridge = hue_bridge
        self._changed = changed
        self._room_observer = room_observer
        self._members: dict[str, set[UUID]] = {}
        self._follower: asyncio.Task[None] | None = None
        self._lights: dict[UUID, m.Light] = {}
        self._rooms: list[m.Room] = []
        self._areas: list[m.EntertainmentConfiguration] = []
        self._area_releases: dict[UUID, int] = {}
        self._service_owners: dict[UUID, UUID] = {}
        self._overlays: dict[UUID, _Overlay] = {}
        self._echoes: dict[UUID, _Echoes] = {}
        self._ready = False

    async def start(self) -> None:
        events = self._hue_bridge.events
        await events.start()
        self._follower = asyncio.create_task(self._follow_bridge(), name="hue-state")

    async def close(self) -> None:
        if self._follower is not None:
            self._follower.cancel()
            await asyncio.gather(self._follower, return_exceptions=True)

    @property
    def ready(self) -> bool:
        return self._ready

    def light(self, light_id: UUID) -> m.Light | None:
        return self._lights.get(light_id)

    def targets(self, rules: list[Ambient]) -> set[UUID]:
        targets: set[UUID] = set()
        if not self._ready:
            return targets
        lights = list(self._lights.values())
        for rule in rules:
            try:
                target = lookup_key(rule.target)
                if rule.kind is TargetKind.LIGHT:
                    targets.add(select_resource(lights, target).id)
                    continue
                members = self._room_lights(target)
                if rule.lights is not None:
                    members = [
                        select_resource(members, lookup_key(selector))
                        for selector in rule.lights
                    ]
                targets.update(lamp.id for lamp in members)
            except ValueError as error:
                logger.warning("Skipping ambient Hue target %s: %s", rule.target, error)
        return targets

    def stream_area(
        self, targets: set[UUID], *, current: UUID | None = None
    ) -> tuple[m.EntertainmentConfiguration, dict[int, UUID]] | None:
        if not targets or not self._ready:
            return None
        if current is None and any(area.is_streaming for area in self._areas):
            return None
        lamps = [self._lights[light_id] for light_id in targets]
        if any(not lamp.is_on or lamp.brightness is None for lamp in lamps):
            return None
        for area in self._areas:
            if area.is_streaming and area.id != current:
                continue
            lit = {item.rid for item in area.light_services or ()}
            if lit and lit != targets:
                continue
            channels = self._channel_lights(area, targets)
            if channels is not None and set(channels.values()) == targets:
                return area, channels
        return None

    def _channel_lights(
        self, area: m.EntertainmentConfiguration, targets: set[UUID]
    ) -> dict[int, UUID] | None:
        lights_by_owner = {self._lights[i].owner.rid: i for i in targets}
        channels: dict[int, UUID] = {}
        for channel in area.channels:
            if len(channel.members) != 1:
                return None
            service = channel.members[0].service
            light_id = None
            if service.rtype == m.ResourceType.LIGHT and service.rid in targets:
                light_id = service.rid
            elif service.rtype == m.ResourceType.ENTERTAINMENT:
                owner = self._service_owners.get(service.rid)
                light_id = None if owner is None else lights_by_owner.get(owner)
            if light_id is None:
                return None
            channels[channel.channel_id] = light_id
        return channels

    def overlay_ids(self) -> tuple[UUID, ...]:
        return tuple(self._overlays)

    def area_releases(self, area_id: UUID) -> int:
        return self._area_releases.get(area_id, 0)

    def last_write(self, light_id: UUID, baseline: float) -> BrightnessWrite:
        overlay = self._overlays.get(light_id)
        if overlay:
            return BrightnessWrite(
                overlay.last if overlay.confirmed else overlay.baseline,
                overlay.changed_at,
            )
        return BrightnessWrite(baseline, 0)

    async def restore(self, light_id: UUID) -> None:
        overlay = self._overlays.get(light_id)
        if overlay is not None:
            await self.dim(light_id, overlay.baseline, 0.3)

    async def dim(self, light_id: UUID, brightness: float, transition: float) -> None:
        lamp = self._lights.get(light_id)
        baseline = adjustable_brightness(lamp)
        if not self._ready or baseline is None:
            return
        now = monotonic()
        overlay = _Overlay(baseline, brightness, now)
        self._overlays[light_id] = overlay
        if light_id not in self._echoes:
            self._echoes[light_id] = _Echoes()
        self._echoes[light_id].record(now, brightness)
        lights = self._hue_bridge.lights
        light = lights.by_id(light_id)
        await light.set(brightness=brightness, fade=transition)
        if self._overlays.get(light_id) is not overlay:
            return
        if brightness == overlay.baseline:
            del self._overlays[light_id]
        else:
            self._overlays[light_id] = replace(overlay, confirmed=True)

    async def _follow_bridge(self) -> None:
        events = self._hue_bridge.events
        async with asyncio.TaskGroup() as tasks:
            mirror: asyncio.Task[None] | None = None
            async for status in events.watch_connection():
                self._ready = False
                self._changed.set()
                if mirror is not None:
                    mirror.cancel()
                    await asyncio.wait([mirror])
                    mirror = None
                if status.connected:
                    mirror = tasks.create_task(self._mirror_changes())

    async def _mirror_changes(self) -> None:
        while True:
            try:
                async with self._hue_bridge.watch() as changes:
                    await self._refresh()
                    async for change in changes:
                        await self._apply_change(change)
                return
            except EventOverflowError:
                logger.warning("Missed Hue events; reading the light state again")

    async def _apply_change(self, event: m.HueEvent) -> None:
        try:
            match event:
                case m.LightEvent():
                    await self._light_changed(event)
                case m.EntertainmentConfigurationEvent():
                    await self._area_changed(event)
                case m.RoomEvent() | m.EntertainmentEvent():
                    await self._refresh()
        except Exception:
            logger.exception("Could not apply a Hue %s event", event.type)
            await self._refresh()

    async def _area_changed(self, event: m.EntertainmentConfigurationEvent) -> None:
        area = next((area for area in self._areas if area.id == event.id), None)
        if area is None or event.channels is not None or event.status is None:
            await self._refresh()
        else:
            owner_changed = (
                event.active_streamer is not None
                and area.active_streamer not in (None, event.active_streamer)
            )
            if event.status == m.StreamingStatus.INACTIVE or owner_changed:
                self._area_releases[area.id] = self.area_releases(area.id) + 1
            area.status = event.status
            if "active_streamer" in event.model_fields_set:
                area.active_streamer = event.active_streamer
            self._changed.set()

    async def _light_changed(self, event: m.LightEvent) -> None:
        lamp = self._lights.get(event.id)
        fields = event.model_dump(exclude_unset=True, exclude=_EVENT_ENVELOPE)
        if lamp is None or not fields or event.operation == "delete":
            await self._refresh()
            return
        if event.on is not None and not event.on.on:
            self._overlays.pop(event.id, None)
        if event.brightness is not None:
            echoes = self._echoes.get(event.id)
            if echoes and echoes.consume(event.brightness, monotonic()):
                fields.pop("dimming", None)
            else:
                self._overlays.pop(event.id, None)
        data = lamp.model_dump()
        if (
            event.xy is not None
            and event.color_temperature is None
            and lamp.color_temperature is not None
        ):
            data["color_temperature"].update(mirek=None, mirek_valid=None)
        for key, value in fields.items():
            if isinstance(value, dict) and isinstance(data.get(key), dict):
                data[key].update(value)
            else:
                data[key] = value
        updated = m.Light.model_validate(data)
        self._lights[event.id] = updated
        self._changed.set()
        power = updated.is_on
        if None not in (lamp.is_on, power) and power != lamp.is_on:
            self._report_power(event.id, on=bool(power))

    def _report_power(self, light_id: UUID, *, on: bool) -> None:
        if self._room_observer is None:
            return
        for room_id, members in self._members.items():
            if light_id in members and all(
                self._lights[key].is_on is False for key in members if key != light_id
            ):
                self._room_observer.changed(room_id, on=on)

    async def _refresh(self) -> None:
        self._ready = False
        self._changed.set()
        clip = self._hue_bridge.clip
        while True:
            try:
                lights, rooms = await asyncio.gather(
                    clip.lights.list(), clip.rooms.list()
                )
                lights.raise_for_errors()
                rooms.raise_for_errors()
                self._lights = {lamp.id: lamp for lamp in lights.data}
                self._rooms = rooms.data
                self._map_rooms()
                await self._load_areas()
                for light_id, overlay in list(self._overlays.items()):
                    lamp = self._lights.get(light_id)
                    dimming = lamp.dimming if lamp and lamp.is_on else None
                    if dimming and abs(dimming.brightness - overlay.last) < 0.5:
                        dimming.brightness = overlay.baseline
                    else:
                        del self._overlays[light_id]
                self._ready = True
                self._changed.set()
                return
            except Exception:
                logger.exception("Could not refresh Hue light state")
                await asyncio.sleep(_REFRESH_RETRY_SECONDS)

    def _map_rooms(self) -> None:
        self._members.clear()
        if self._room_observer is None:
            return
        for room_id, selector in self._room_observer.selectors.items():
            try:
                target = lookup_key(selector)
                members = self._room_lights(target)
            except ValueError:
                logger.warning("Cannot observe Hue room %r", selector)
                continue
            self._members[room_id] = {lamp.id for lamp in members}

    def _room_lights(self, target: str | UUID) -> list[m.Light]:
        room = select_resource(self._rooms, target)
        children = {child.rid for child in room.children}
        return [
            lamp
            for lamp in self._lights.values()
            if lamp.id in children or lamp.owner.rid in children
        ]

    async def _load_areas(self) -> None:
        self._areas = []
        self._service_owners.clear()
        clip = self._hue_bridge.clip
        if clip.credentials.hue_client_key is None:
            return
        try:
            areas = await clip.entertainment.list()
            areas.raise_for_errors()
            if areas.data:
                services = await clip.entertainment_services.list()
                services.raise_for_errors()
                self._service_owners = {
                    service.id: service.owner.rid
                    for service in services.data
                    if service.owner is not None
                }
                self._areas = areas.data
        except Exception:
            logger.exception("Could not resolve Hue entertainment channels")


def adjustable_brightness(lamp: m.Light | None) -> float | None:
    if lamp is None or not lamp.is_on or lamp.mode == "streaming":
        return None
    return lamp.brightness
