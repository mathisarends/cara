import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial

from harnessed import Plugin, PluginScope, hook
from hueify import Hue, MissingCredentialsError, Room, Scene
from hueify.clip import models as m
from pydantic import ValidationError

from cara.situation import RoomId, RoomSettings
from cara.voice import CollectCommands, VoiceCommand

from .actions import lookup_key, select_resource
from .voice import HueLightsRule, HueSceneRule

logger = logging.getLogger(__name__)

_REFRESH_SECONDS = 60


@dataclass(frozen=True, slots=True)
class _LitRoom:
    lights: Room
    scenes: tuple[Scene, ...]


class HueCommands(Plugin):
    def __init__(self, rooms: Mapping[RoomId, RoomSettings]) -> None:
        super().__init__()
        self._rooms = rooms
        self._lit_rooms: dict[RoomId, _LitRoom] = {}

    async def setup(self, scope: PluginScope) -> None:
        try:
            hue_bridge = Hue(timeout=3)
        except (MissingCredentialsError, ValidationError):
            logger.info("Skipping Hue commands without valid bridge credentials")
            return
        await scope.enter(hue_bridge)
        task = asyncio.create_task(self._refresh(hue_bridge), name="hue-commands")

        async def stop() -> None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        scope.effect(stop)

    @hook(CollectCommands)
    def _contribute(self, event: CollectCommands) -> None:
        for room_id, room in self._lit_rooms.items():
            name = self._rooms[room_id].name
            lights = {
                "hue.on": VoiceCommand(f"turn lights on in {name}", room.lights.on),
                "hue.off": VoiceCommand(f"turn lights off in {name}", room.lights.off),
            }
            for rule in event.rules:
                if isinstance(rule, HueLightsRule):
                    templates = rule.templates(event.room_id, room_id)
                    phrases = (p.format(room=name) for p in templates)
                    event.catalog.add(phrases, lights[rule.action])
            for scene in room.scenes:
                _scene(event, scene, room_id, name=name)

    async def _refresh(self, hue_bridge: Hue) -> None:
        while True:
            try:
                await self._discover(hue_bridge)
            except Exception:
                self._lit_rooms = {}
                logger.exception("Could not refresh Hue voice commands")
            await asyncio.sleep(_REFRESH_SECONDS)

    async def _discover(self, hue_bridge: Hue) -> None:
        rooms = await hue_bridge.rooms.list()
        lights: dict[RoomId, Room] = {}
        for room_id, settings in self._rooms.items():
            if settings.hue_room is None:
                continue
            selector = lookup_key(settings.hue_room)
            try:
                lights[room_id] = select_resource(rooms, selector)
            except ValueError:
                logger.warning("Cannot resolve Hue room %r", settings.hue_room)
        saved = await hue_bridge.scenes.read_all()
        self._lit_rooms = {
            room_id: _LitRoom(room, _room_scenes(hue_bridge, room, saved))
            for room_id, room in lights.items()
        }


def _room_scenes(
    hue_bridge: Hue, room: Room, saved: list[m.Scene]
) -> tuple[Scene, ...]:
    return tuple(
        Scene(hue_bridge.clip, state.id, state.name)
        for state in saved
        if state.name and state.group.rid == room.id
    )


def _scene(event: CollectCommands, scene: Scene, room_id: str, *, name: str) -> None:
    if not scene.name:
        return
    command = VoiceCommand(f"activate scene {scene.name} in {name}", scene.activate)
    for rule in event.rules:
        if not isinstance(rule, HueSceneRule):
            continue
        if rule.scene is not None and rule.scene.casefold() != scene.name.casefold():
            continue
        templates = rule.templates(event.room_id, room_id)
        phrases = (p.format(room=name, scene=scene.name) for p in templates)
        keyterm = None
        if room_id == event.room_id and rule.scene is None:
            keyterm = _scene_hint(event, templates, scene.name, command=command)
        event.catalog.add(phrases, command, keyterm=keyterm)


def _scene_hint(
    event: CollectCommands,
    templates: tuple[str, ...],
    name: str,
    *,
    command: VoiceCommand,
) -> str | None:
    hint = next((p for p in templates if "{room}" not in p), None)
    if hint is None:
        return None
    prefix = hint.removesuffix("{scene}").strip().lower()
    if prefix and hint.endswith("{scene}"):
        spelling = "".join(name.lower().split())
        variant = partial(
            _scene_variant, prefix=prefix, spelling=spelling, command=command
        )
        event.catalog.add_variant(variant)
    return hint.format(scene=name)


def _scene_variant(
    transcript: str, *, prefix: str, spelling: str, command: VoiceCommand
) -> VoiceCommand | None:
    if not transcript.startswith(prefix):
        return None
    heard = "".join(transcript.removeprefix(prefix).split())
    if not heard.isalpha() or len(heard) != len(spelling):
        return None
    if heard == spelling:
        return command
    if (
        len(spelling) >= 9
        and sum(a != b for a, b in zip(heard, spelling, strict=True)) == 1
    ):
        return command
    return None
