import asyncio
import logging
from pathlib import Path

from harnessed import Plugin, SkillSource, hook
from hueify import Hueify, MissingCredentialsError

from cara.core.voice.lifecycle import (
    AssistantSpeechStarted,
    AssistantTurnStarted,
    UserTurnStarted,
    VoiceConversationEnded,
    WakeWordDetected,
)
from cara.extensions.hue.actions import apply_action
from cara.extensions.hue.rules import Activity, load_actions

logger = logging.getLogger(__name__)

_SKILLS_DIRECTORY = Path(__file__).parent / "skills"


class HueSkills(Plugin):
    """Teach Cara to control Hue lights through hueify and to edit activity rules."""

    def skills(self) -> list[SkillSource]:
        return [_SKILLS_DIRECTORY]


class HueActivity(Plugin):
    """Apply the lighting rules in hue.yaml to Cara's voice lifecycle events."""

    def __init__(self, rules_path: Path) -> None:
        super().__init__()
        self._rules_path = rules_path

    @hook(WakeWordDetected)
    async def _on_wake_word(self, event: WakeWordDetected) -> None:
        await self._apply_rules(Activity.WAKE_WORD)

    @hook(UserTurnStarted)
    async def _on_listening(self, event: UserTurnStarted) -> None:
        await self._apply_rules(Activity.LISTENING)

    @hook(AssistantTurnStarted)
    async def _on_thinking(self, event: AssistantTurnStarted) -> None:
        await self._apply_rules(Activity.THINKING)

    @hook(AssistantSpeechStarted)
    async def _on_speaking(self, event: AssistantSpeechStarted) -> None:
        await self._apply_rules(Activity.SPEAKING)

    @hook(VoiceConversationEnded)
    async def _on_idle(self, event: VoiceConversationEnded) -> None:
        await self._apply_rules(Activity.IDLE)

    async def _apply_rules(self, activity: Activity) -> None:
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
