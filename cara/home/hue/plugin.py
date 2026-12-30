import asyncio
import logging
from collections.abc import Callable, Mapping
from functools import partial
from itertools import chain
from pathlib import Path
from uuid import UUID

from harnessed import Plugin, PluginScope, hook
from hueify import Hue, MissingCredentialsError

from cara.voice.lifecycle import (
    AssistantSpeechCompleted,
    AssistantSpeechStarted,
    AssistantTurnStarted,
    ListeningTimeoutWarning,
    SessionStarted,
    SessionStopped,
    UserSpeechStarted,
    UserTurnStarted,
    VoiceConversationEnded,
    VoiceOpening,
    VoiceTurnEnded,
    VoiceTurnInterrupted,
    WakeWordDetected,
)

from .actions import apply_action
from .ambient import AmbientLighting
from .beatsync import HueBeatSync
from .rules import Activity, Ambient, StaticAction, load_rules
from .state import RoomLightChanged, RoomObserver

logger = logging.getLogger(__name__)


class HueActivity(Plugin):
    def __init__(
        self,
        rules_path: Path,
        *,
        beat_sync: HueBeatSync | None = None,
        rooms: Mapping[str, str] | None = None,
        on_light_change: RoomLightChanged | None = None,
    ) -> None:
        super().__init__()
        self._rules_path = rules_path
        self._beat_sync = beat_sync
        self._room_observer = None
        if rooms and on_light_change is not None:
            self._room_observer = RoomObserver(rooms, on_light_change)
        self._ambient: AmbientLighting | None = None
        self._warning_turn: UUID | None = None
        self._observe_speech: Callable[[], Callable[[UUID], float]] | None = None
        self._speech_level: Callable[[UUID], float] | None = None

    async def setup(self, scope: PluginScope) -> None:
        scope.effect(self._close)

    @hook(VoiceOpening)
    def _on_opening(self, event: VoiceOpening) -> None:
        self._observe_speech = event.observe_speech

    @hook(SessionStarted)
    async def _warm_cache(self, _event: SessionStarted) -> None:
        try:
            rules = await asyncio.to_thread(load_rules, self._rules_path)
            actions = chain.from_iterable(rules.values())
            uses_ambient = any(isinstance(action, Ambient) for action in actions)
            if uses_ambient or self._room_observer is not None:
                await self._start_ambient()
        except MissingCredentialsError:
            logger.info("Skipping Hue observation without bridge credentials")
        except Exception:
            logger.exception("Could not prepare Hue ambient feedback")

    async def _start_ambient(self) -> AmbientLighting:
        if self._ambient is None:
            ambient = AmbientLighting(self._room_observer)
            try:
                await ambient.start()
            except BaseException:
                await ambient.close()
                raise
            self._ambient = ambient
            if self._beat_sync is not None:
                self._beat_sync.bind_ambient(ambient.clear)
            if self._observe_speech is not None:
                self._speech_level = self._observe_speech()
        return self._ambient

    @hook(WakeWordDetected)
    async def _on_wake_word(self, _event: WakeWordDetected) -> None:
        await self._apply_rules(Activity.WAKE_WORD)

    @hook(UserTurnStarted)
    async def _on_listening(self, _event: UserTurnStarted) -> None:
        self._warning_turn = None
        await self._apply_rules(Activity.LISTENING)

    @hook(ListeningTimeoutWarning)
    async def _on_warning(self, event: ListeningTimeoutWarning) -> None:
        await self._apply_rules(Activity.TIMEOUT_WARNING, event.turn_id)

    @hook(UserSpeechStarted)
    async def _on_user_speech(self, event: UserSpeechStarted) -> None:
        if self._warning_turn == event.turn_id:
            self._warning_turn = None
            await self._apply_rules(Activity.LISTENING)
        if self._ambient:
            self._ambient.heard_speech()

    @hook(AssistantTurnStarted)
    async def _on_thinking(self, _event: AssistantTurnStarted) -> None:
        await self._apply_rules(Activity.THINKING)

    @hook(AssistantSpeechStarted)
    async def _on_speaking(self, event: AssistantSpeechStarted) -> None:
        await self._apply_rules(Activity.SPEAKING, event.turn_id)

    @hook(  # pyright: ignore[reportCallIssue] -- harnessed types a shared hook with one event type
        AssistantSpeechCompleted,
        VoiceTurnInterrupted,  # pyright: ignore[reportArgumentType] -- see above
        VoiceTurnEnded,  # pyright: ignore[reportArgumentType] -- see above
    )
    async def _on_end(
        self, _event: AssistantSpeechCompleted | VoiceTurnInterrupted | VoiceTurnEnded
    ) -> None:
        if self._ambient:
            await self._ambient.clear()

    @hook(SessionStopped)
    async def _on_stop(self, _event: SessionStopped) -> None:
        await self._close()

    async def _close(self) -> None:
        if self._ambient:
            if self._beat_sync is not None:
                self._beat_sync.bind_ambient(None)
            await self._ambient.close()
            self._ambient = None
        self._speech_level = None
        self._observe_speech = None

    @hook(VoiceConversationEnded)
    async def _on_idle(self, _event: VoiceConversationEnded) -> None:
        await self._apply_rules(Activity.IDLE)

    async def _apply_rules(
        self, activity: Activity, turn_id: UUID | None = None
    ) -> None:
        try:
            rules = await asyncio.to_thread(load_rules, self._rules_path)
            actions = rules.get(activity, [])
            if activity == Activity.TIMEOUT_WARNING:
                if not actions:
                    return
                self._warning_turn = turn_id
            ambient_rules = [
                action for action in actions if isinstance(action, Ambient)
            ]
            static_rules = [
                action for action in actions if not isinstance(action, Ambient)
            ]
            keeps_ambient = ambient_rules and not static_rules
            ends_ambient = activity != Activity.WAKE_WORD and not keeps_ambient
            if self._ambient and ends_ambient:
                await self._ambient.clear()
            if static_rules:
                await _apply_static(activity, static_rules)
            if not ambient_rules:
                return
            ambient = await self._start_ambient()
            if self._beat_sync is not None and self._beat_sync.switching:
                return
            level = (
                partial(self._speech_level, turn_id)
                if self._speech_level and turn_id
                else None
            )
            ambient.show(activity, ambient_rules, level)
        except MissingCredentialsError:
            logger.warning("Hue activity needs HUE_BRIDGE_IP and HUE_APP_KEY")
        except Exception:
            logger.exception("Could not load Hue rules or connect for %s", activity)
            if self._ambient and activity != Activity.WAKE_WORD:
                await self._ambient.clear()


async def _apply_static(activity: Activity, actions: list[StaticAction]) -> None:
    async with Hue() as hue_bridge:
        for action in actions:
            try:
                await apply_action(hue_bridge, action)
            except Exception:
                logger.exception("Hue %s failed for %s", activity, action.target)
