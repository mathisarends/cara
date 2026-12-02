import asyncio
import logging
from pathlib import Path
from uuid import UUID

from harnessed import Plugin, hook
from hueify import Hueify, MissingCredentialsError

from cara.hue.rules import Activity, FadeOff, HueAction, Pulse, load_actions
from cara.voice.lifecycle import (
    AssistantSpeechStarted,
    AssistantTurnStarted,
    UserTurnStarted,
    VoiceConversationEnded,
    VoiceLifecycleEvent,
    WakeWordDetected,
)

_logger = logging.getLogger(__name__)
_activities: dict[type[VoiceLifecycleEvent], Activity] = {
    WakeWordDetected: "wake_word",
    UserTurnStarted: "listening",
    AssistantTurnStarted: "thinking",
    AssistantSpeechStarted: "speaking",
    VoiceConversationEnded: "idle",
}


class HueActivity(Plugin):
    def __init__(self, rules_path: Path) -> None:
        super().__init__()
        self._rules_path = rules_path

    @hook(*_activities)
    async def _on_activity(self, event: VoiceLifecycleEvent) -> None:
        activity = _activities[type(event)]
        try:
            actions = await asyncio.to_thread(load_actions, self._rules_path, activity)
            if not actions:
                return
            async with Hueify() as hue_bridge:
                for action in actions:
                    try:
                        await _apply(hue_bridge, action)
                    except Exception:
                        _logger.exception(
                            "Hue %s failed for %s", activity, action.target
                        )
        except MissingCredentialsError:
            _logger.warning("Hue activity needs HUE_BRIDGE_IP and HUE_APP_KEY")
        except Exception:
            _logger.exception("Could not load Hue rules or connect for %s", activity)


async def _apply(hue_bridge: Hueify, action: HueAction) -> None:
    resources = hue_bridge.lights if action.kind == "light" else hue_bridge.rooms
    try:
        target_id = UUID(action.target)
    except ValueError:
        available = await resources.list()
        if available.errors:
            raise RuntimeError(f"Hue lookup failed: {available.errors}")
        matches = [
            resource.id
            for resource in available.data
            if resource.metadata.name == action.target
        ]
        if len(matches) != 1:
            raise ValueError(
                f"Expected one Hue {action.kind} named {action.target!r}, found {len(matches)}"
            )
        target_id = matches[0]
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
    if response.errors:
        raise RuntimeError(f"Hue bridge rejected {action.action}: {response.errors}")
