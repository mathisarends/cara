from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from hueify import Hue, Light, LightControl, Room
from hueify.clip import models as m

from .rules import (
    FadeOff,
    LabeledResource,
    LightAction,
    Pulse,
    RecallScene,
    Selector,
    StaticAction,
)


class _Resource(Protocol):
    @property
    def id(self) -> UUID: ...

    @property
    def name(self) -> str | None: ...


class _Collection[T](Protocol):
    def by_id(self, resource_id: UUID) -> T: ...

    async def by_name(self, name: str) -> T: ...


async def apply_action(hue_bridge: Hue, action: StaticAction) -> None:
    if action.lights == []:
        return
    if action.kind == "light":
        light = await _find(hue_bridge.lights, action.target)
        await _apply_light_action(light, action)
        return

    room = await _find(hue_bridge.rooms, action.target)
    lights = None
    if action.lights is not None:
        members = await room.lights.list()
        lights = list(
            dict.fromkeys(
                select_resource(members, lookup_key(light)) for light in action.lights
            )
        )

    if isinstance(action, RecallScene):
        await _recall_scene(hue_bridge, room, action.scene, lights)
    elif lights is None:
        await _apply_light_action(room, action)
    else:
        for light in lights:
            await _apply_light_action(light, action)


def lookup_key(selector: Selector) -> str | UUID:
    if isinstance(selector, LabeledResource):
        return selector.id
    try:
        return UUID(selector)
    except ValueError:
        return selector


def select_resource[T: _Resource](resources: Sequence[T], selector: str | UUID) -> T:
    matches = [resource for resource in resources if _matches(resource, selector)]
    if len(matches) != 1:
        raise ValueError(
            f"Expected one Hue resource matching {selector!r}, found {len(matches)}"
        )
    return matches[0]


async def _find[T](collection: _Collection[T], selector: Selector) -> T:
    key = lookup_key(selector)
    if isinstance(key, UUID):
        return collection.by_id(key)
    return await collection.by_name(key)


def _matches(resource: _Resource, selector: str | UUID) -> bool:
    if isinstance(selector, UUID):
        return resource.id == selector
    # Compare names like Hueify's own by_name(), which finds the action targets.
    return (
        resource.name is not None
        and resource.name.strip().casefold() == selector.strip().casefold()
    )


async def _recall_scene(
    hue_bridge: Hue, room: Room, selector: Selector, lights: list[Light] | None
) -> None:
    scenes = await room.scenes.read_all()
    scene = select_resource(scenes, lookup_key(selector))
    if lights is None:
        saved_scene = hue_bridge.scenes.by_id(scene.id)
        await saved_scene.activate()
        return
    states = {
        entry.target.rid: entry.action
        for entry in scene.actions
        if entry.target.rtype == m.ResourceType.LIGHT
    }
    missing = {light.id for light in lights}.difference(states)
    if missing:
        raise ValueError(f"Scene {scene.name!r} has no saved state for {missing}")
    for light in lights:
        response = await hue_bridge.clip.lights.update(light.id, states[light.id])
        response.raise_for_errors()


async def _apply_light_action(target: LightControl, action: LightAction) -> None:
    if isinstance(action, Pulse):
        await target.identify()
    elif isinstance(action, FadeOff):
        await target.off(fade=action.seconds)
    else:
        await target.on(
            brightness=action.brightness, color=action.color, fade=action.seconds
        )
