import logging
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from functools import partial

from harnessed import Plugin, PluginScope, needs
from harnessed.events import ApprovalNeededEvent
from harnessed.kernel import Key
from harnessed.openai_live import (
    Announcements,
    VoiceAgent,
    VoiceDeliveryFailedEvent,
    VoiceResult,
)
from openai import AsyncOpenAI

from cara.agent import Conversation
from cara.devices import LiveCameras
from cara.situation import VoiceOrigin
from cara.voice.backend import VoiceBackend

from .effect import VoiceEffect
from .guest import GuestAccess
from .media import LiveCall, MicrophoneTrack, connect, observe_usage
from .prompts import ANSWER_INSTRUCTIONS, live_instructions, live_options
from .settings import OpenAILiveSettings
from .turns import LiveTurns
from .video import VideoSessions

logger = logging.getLogger(__name__)


class OpenAILive(Plugin):
    _conversation = needs(Conversation)

    def __init__(
        self,
        live_settings: OpenAILiveSettings,
        *,
        persona_key: Key[str],
        language: str | None,
        voice_effect: VoiceEffect | None = None,
        cameras: LiveCameras | None = None,
        on_speech: Callable[[VoiceOrigin], None] | None = None,
        guest_access: GuestAccess | None = None,
    ) -> None:
        super().__init__()
        self._live_settings = live_settings
        self._persona_key = persona_key
        self._language = language
        self._voice_effect = voice_effect
        self._cameras = cameras
        self._on_speech = on_speech
        self._guest_access = guest_access

    async def setup(self, scope: PluginScope) -> None:
        openai = _live_client()
        await scope.enter(openai)
        sessions: Conversation | VideoSessions = self._conversation
        settings = self._live_settings
        if settings.video:
            if self._cameras is None:
                raise ValueError("Live video needs a camera")
            sessions = VideoSessions(self._conversation, self._cameras)
        announcements = Announcements(approval="")

        @asynccontextmanager
        async def open_call(microphone: MicrophoneTrack) -> AsyncGenerator[LiveCall]:
            async with sessions.session() as session:
                persona = session.scope.get(self._persona_key)
                instructions = live_instructions(
                    persona, self._language, video=settings.video
                )
                voice_agent = VoiceAgent(
                    sessions,
                    model=settings.model,
                    instructions=instructions,
                    answer_instructions=ANSWER_INSTRUCTIONS,
                    announcements=announcements,
                    provider_options=live_options(
                        settings, self._conversation.recent_dialogue
                    ),
                    client=openai,
                )
                async with connect(
                    voice_agent, microphone, settings, session=session
                ) as call:
                    yield call

        guest_call = None
        if self._guest_access is not None:
            guest_call = partial(
                self._guest_access.open_call,
                openai=openai,
                settings=settings,
                language=self._language,
            )
        backend = LiveTurns(
            open_call,
            self._conversation,
            guest_call=guest_call,
            speech_start_timeout_seconds=settings.speech_start_timeout_seconds,
            voice_effect=self._voice_effect,
            on_speech=self._on_speech,
        )
        scope.effect(backend.close)
        scope.provide(VoiceBackend, backend)


async def attach_live(conversation: Conversation, session_id: str) -> VoiceResult:
    announcements = Announcements(approval="")
    async with _live_client() as openai:
        voice_agent = VoiceAgent(
            conversation,
            answer_instructions=ANSWER_INSTRUCTIONS,
            announcements=announcements,
            client=openai,
        )
        async with voice_agent.attach(session_id, on_event=observe_usage) as stream:
            async for event in stream:
                match event:
                    case ApprovalNeededEvent(request_id=request_id):
                        await stream.session.approvals.deny(request_id)
                    case VoiceDeliveryFailedEvent(channel=channel, code=code):
                        logger.warning(
                            "GPT-Live rejected a %s update (%s)", channel, code
                        )
            return await stream.result()


def _live_client() -> AsyncOpenAI:
    return AsyncOpenAI(timeout=15, max_retries=0)
