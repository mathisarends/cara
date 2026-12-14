import asyncio
import logging
from collections.abc import Mapping
from functools import partial

from harnessed import Plugin, PluginScope, hook
from hueify import Hue, MissingCredentialsError, Room, Scene
from pydantic import ValidationError

from cara.situation import RoomSettings
from cara.voice import CollectCommands, VoiceCommand

from .actions import lookup_key, select_resource
from .voice import HueLightsRule, HueSceneRule

logger = logging.getLogger(__name__)

_REFRESH_SECONDS = 60


class HueCommands(Plugin):
    """Keep bridge discovery off the speech path, including scene name changes."""

    def __init__(self, rooms: Mapping[str, RoomSettings]) -> None:
        super().__init__()
        self._rooms = rooms
        self._targets: dict[str, Room] = {}
        self._scenes: dict[str, list[Scene]] = {}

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
        for room_id, target in self._targets.items():
            name = self._rooms[room_id].name
            lights = {
                "hue.on": VoiceCommand(f"turn lights on in {name}", target.on),
                "hue.off": VoiceCommand(f"turn lights off in {name}", target.off),
            }
            for rule in event.rules:
                if isinstance(rule, HueLightsRule):
                    templates = rule.templates(event.room_id, room_id)
                    phrases = (p.format(room=name) for p in templates)
                    event.catalog.add(phrases, lights[rule.action])
            for scene in self._scenes.get(room_id, []):
                _scene(event, scene, room_id, name)

    async def _refresh(self, hue_bridge: Hue) -> None:
        while True:
            try:
                await self._discover(hue_bridge)
            except Exception:
                # Disconnects and invalid bridge responses must not stop voice.
                self._targets = {}
                self._scenes = {}
                logger.exception("Could not refresh Hue voice commands")
            await asyncio.sleep(_REFRESH_SECONDS)

    async def _discover(self, hue_bridge: Hue) -> None:
        rooms = await hue_bridge.rooms.list()
        targets: dict[str, Room] = {}
        for room_id, settings in self._rooms.items():
            if settings.hue_room is None:
                continue
            selector = lookup_key(settings.hue_room)
            try:
                targets[room_id] = select_resource(rooms, selector)
            except ValueError:
                logger.warning("Cannot resolve Hue room %r", settings.hue_room)
        scenes: dict[str, list[Scene]] = {}
        for state in await hue_bridge.scenes.read_all():
            for room_id, target in targets.items():
                if state.group.rid == target.id and state.name:
                    scene = Scene(hue_bridge.clip, state.id, state.name)
                    scenes.setdefault(room_id, []).append(scene)
        self._targets = targets
        self._scenes = scenes


def _scene(event: CollectCommands, scene: Scene, room_id: str, name: str) -> None:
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
            keyterm = _scene_hint(event, templates, scene.name, command)
        event.catalog.add(phrases, command, keyterm=keyterm)


def _scene_hint(
    event: CollectCommands, templates: tuple[str, ...], name: str, command: VoiceCommand
) -> str | None:
    # Use the first unqualified template for recognition in this room.
    hint = next((p for p in templates if "{room}" not in p), None)
    if hint is None:
        return None
    prefix = hint.removesuffix("{scene}").strip().lower()
    if prefix and hint.endswith("{scene}"):
        spelling = "".join(name.lower().split())
        variant = partial(_scene_variant, prefix, spelling, command)
        event.catalog.add_variant(variant)
    return hint.format(scene=name)


def _scene_variant(
    prefix: str, spelling: str, command: VoiceCommand, transcript: str
) -> VoiceCommand | None:
    # Allow spelling variations only in the scene name, never in the request.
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
