import asyncio
import logging
from pathlib import Path

from harnessed import Plugin, hook
from hueify import Hueify, MissingCredentialsError

from cara.hue.actions import apply_action
from cara.hue.rules import Activity, load_actions
from cara.voice.lifecycle import (
    AssistantSpeechStarted,
    AssistantTurnStarted,
    UserTurnStarted,
    VoiceConversationEnded,
    VoiceLifecycleEvent,
    WakeWordDetected,
)

logger = logging.getLogger(__name__)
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
                        await apply_action(hue_bridge, action)
                    except Exception:
                        logger.exception(
                            "Hue %s failed for %s", activity, action.target
                        )
        except MissingCredentialsError:
            logger.warning("Hue activity needs HUE_BRIDGE_IP and HUE_APP_KEY")
        except Exception:
            logger.exception("Could not load Hue rules or connect for %s", activity)
