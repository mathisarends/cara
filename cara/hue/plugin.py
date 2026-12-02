import asyncio
import logging
from uuid import UUID

from harnessed import Plugin, hook, tool
from hueify import Hueify, MissingCredentialsError

from cara.hue.rules import Activity, FadeOff, HueAction, HueRules, Pulse, TargetKind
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
    def __init__(self, hue_rules: HueRules) -> None:
        super().__init__()
        self._hue_rules = hue_rules

    @hook(*_activities)
    async def _on_activity(self, event: VoiceLifecycleEvent) -> None:
        activity = _activities[type(event)]
        try:
            actions = await asyncio.to_thread(self._hue_rules.actions, activity)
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
        available = await _targets(hue_bridge, action.kind)
        matches = [rid for rid, name in available.items() if name == action.target]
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


async def _targets(hue_bridge: Hueify, kind: TargetKind) -> dict[UUID, str]:
    resources = hue_bridge.lights if kind == "light" else hue_bridge.rooms
    available = await resources.list()
    if available.errors:
        raise RuntimeError(f"Hue lookup failed: {available.errors}")
    return {resource.id: resource.metadata.name for resource in available.data}


class HueSettingsTools(Plugin):
    def __init__(self, hue_rules: HueRules) -> None:
        super().__init__()
        self._hue_rules = hue_rules

    @tool(readonly=True)
    async def list_hue_targets(self, kind: TargetKind) -> dict[str, str]:
        """List Hue lights or rooms as a mapping of stable IDs to display names."""
        async with Hueify() as hue_bridge:
            targets = await _targets(hue_bridge, kind)
            return {str(rid): name for rid, name in targets.items()}

    @tool(readonly=True)
    async def read_hue_rules(self) -> str:
        """Read the current activity lighting YAML before editing it."""
        return await asyncio.to_thread(self._hue_rules.read)

    @tool
    async def write_hue_rules(self, content: str) -> str:
        """Replace the activity lighting YAML. Preserve unrelated rules from read_hue_rules.

        Map wake_word, listening, thinking, speaking or idle to lists of actions.
        For example: wake_word: [{kind: light, target: Desk, action: pulse}]
        kind is light or room. target is an exact Hue name or ID from list_hue_targets.
        fade_on accepts brightness (1-100), quoted #RRGGBB color and fade seconds.
        fade_off accepts seconds. A missing event or empty list skips it. {} disables all.
        """
        await asyncio.to_thread(self._hue_rules.replace, content)
        return "Saved Hue activity rules."
