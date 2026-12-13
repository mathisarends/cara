import asyncio
import logging
from collections.abc import Mapping
from functools import partial

from harnessed import Plugin, PluginScope, hook
from hueify import Hue, MissingCredentialsError, Room, Scene
from pydantic import ValidationError

from cara.situation import RoomSettings
from cara.voice import CollectCommands, CommandCatalog, VoiceCommand

from .actions import lookup_key, select_resource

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
            locations = [f" im {name}", f" in der {name}"]
            if room_id == event.room_id:
                locations.append("")
            _lights(event.catalog, target, name, locations)
            for scene in self._scenes.get(room_id, []):
                _scene(event.catalog, scene, name, locations)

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


def _lights(
    catalog: CommandCatalog, target: Room, name: str, locations: list[str]
) -> None:
    for word, action, summary in (("an", target.on, "on"), ("aus", target.off, "off")):
        command = VoiceCommand(f"turn lights {summary} in {name}", action)
        for location in locations:
            light = f"Licht{location} {word}"
            phrases = (
                light,
                f"Mach {light}",
                f"Mach das {light}",
                f"Mach bitte das {light}",
                f"Schalte das {light}",
                f"Licht {word}{location}",
            )
            catalog.add(phrases, command)


def _scene(
    catalog: CommandCatalog, scene: Scene, name: str, locations: list[str]
) -> None:
    command = VoiceCommand(f"activate scene {scene.name} in {name}", scene.activate)
    for location in locations:
        phrase = f"Szene {scene.name}{location}"
        phrases = (phrase, f"Aktiviere {phrase}", f"Aktiviere die {phrase}")
        catalog.add(phrases, command, keyterm=phrase if not location else None)
    if "" in locations and scene.name:
        spelling = "".join(scene.name.lower().split())
        variant = partial(_scene_variant, spelling, command)
        catalog.add_variant(variant)


def _scene_variant(
    spelling: str, command: VoiceCommand, transcript: str
) -> VoiceCommand | None:
    # Keep the explicit scene prefix. STT may join or split a compound and
    # substitute one sound, e.g. "Szene Start Regen" for "Szene Stadtregen".
    if not transcript.startswith("szene"):
        return None
    heard = "".join(transcript.removeprefix("szene").split())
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
