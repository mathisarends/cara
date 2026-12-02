from collections.abc import Sequence
from uuid import UUID

from hueify import HueApiResponse, Hueify, LightNamespace, RoomNamespace, Scene
from hueify.models import NamedResource, ResourceType

from cara.extensions.hue.rules import (
    FadeOff,
    LabeledResource,
    LightAction,
    Pulse,
    RecallScene,
    Selector,
    StaticAction,
)


async def apply_action(hue_bridge: Hueify, action: StaticAction) -> None:
    if action.lights == []:
        return
    resources = hue_bridge.lights if action.kind == "light" else hue_bridge.rooms
    target = lookup_key(action.target)
    if isinstance(target, UUID):
        target_id = target
    else:
        available = await resources.list()
        check_response(available)
        target_id = select_resource(available.data, target).id

    light_ids = None
    if action.lights is not None:
        members = await hue_bridge.rooms.lights(target_id)
        light_ids = list(
            dict.fromkeys(
                select_resource(members, lookup_key(light)).id
                for light in action.lights
            )
        )

    if isinstance(action, RecallScene):
        scenes = await hue_bridge.rooms.scenes(target_id)
        scene = select_resource(scenes, lookup_key(action.scene))
        await _apply_scene(hue_bridge, scene, light_ids)
    elif light_ids is None:
        await _apply_light_action(resources, target_id, action)
    else:
        for light_id in light_ids:
            await _apply_light_action(hue_bridge.lights, light_id, action)


def lookup_key(selector: Selector) -> str | UUID:
    if isinstance(selector, LabeledResource):
        return selector.id
    try:
        return UUID(selector)
    except ValueError:
        return selector


def select_resource[T: NamedResource](
    resources: Sequence[T], selector: str | UUID
) -> T:
    matches = [
        resource
        for resource in resources
        if resource.id == selector or resource.metadata.name == selector
    ]
    if len(matches) != 1:
        raise ValueError(
            f"Expected one Hue resource matching {selector!r}, found {len(matches)}"
        )
    return matches[0]


async def _apply_scene(
    hue_bridge: Hueify, scene: Scene, light_ids: list[UUID] | None
) -> None:
    if light_ids is None:
        response = await hue_bridge.scenes.activate(scene.id)
        check_response(response)
        return
    states = {
        entry.target.rid: entry.action
        for entry in scene.actions
        if entry.target.rtype == ResourceType.LIGHT
    }
    missing = set(light_ids).difference(states)
    if missing:
        raise ValueError(
            f"Scene {scene.metadata.name!r} has no saved state for {missing}"
        )
    for light_id in light_ids:
        response = await hue_bridge.lights.apply(light_id, states[light_id])
        check_response(response)


async def _apply_light_action(
    resources: LightNamespace | RoomNamespace, target_id: UUID, action: LightAction
) -> None:
    if isinstance(action, Pulse):
        response = await resources.identify(target_id)
    elif isinstance(action, FadeOff):
        response = await resources.turn_off(target_id, transition=action.seconds)
    elif action.color is not None:
        response = await resources.set_hex(
            target_id,
            action.color,
            brightness=action.brightness,
            transition=action.seconds,
        )
    else:
        response = await resources.turn_on(
            target_id, brightness=action.brightness, transition=action.seconds
        )
    check_response(response)


def check_response(response: HueApiResponse) -> None:
    if response.errors:
        raise RuntimeError(f"Hue bridge returned errors: {response.errors}")
