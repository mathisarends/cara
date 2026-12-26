import logging
from collections.abc import Callable

from harnessed import Plugin, PluginScope, needs
from harnessed.events import ApprovalNeededEvent
from harnessed.integrations.openai_live import (
    Announcements,
    VoiceAgent,
    VoiceDeliveryFailedEvent,
    VoiceInstructions,
    VoiceOptions,
    VoiceResult,
)
from openai import AsyncOpenAI
from vocalbin.openai import Credentials

from cara.agent import LiveThread
from cara.situation import VoiceOrigin
from cara.voice import reply_language_instruction
from cara.voice.spoken import VoiceBackend

from .media import observe_usage
from .settings import OpenAILiveSettings
from .turns import AnnouncementVoice, LiveTurns

logger = logging.getLogger(__name__)


class OpenAILive(Plugin):
    _live_thread = needs(LiveThread)

    def __init__(
        self,
        live_settings: OpenAILiveSettings,
        *,
        language: str | None,
        speech_start_timeout_seconds: float,
        announcement_voice: AnnouncementVoice,
        on_speech: Callable[[VoiceOrigin], None] | None = None,
    ) -> None:
        super().__init__()
        self._live_settings = live_settings
        self._language = language
        self._speech_start_timeout_seconds = speech_start_timeout_seconds
        self._announcement_voice = announcement_voice
        self._on_speech = on_speech

    async def setup(self, scope: PluginScope) -> None:
        openai = _live_client()
        await scope.enter(openai)
        instructions = VoiceInstructions(
            persona=(
                "You are Cara, a voice assistant at home. Give short spoken replies. "
                + reply_language_instruction(self._language)
            ),
            backchannels="Stay silent while the user speaks. Wait for the "
            "backend result before speaking when you delegate.",
        )
        announcements = Announcements(approval="")
        delay_ms = self._live_settings.acknowledgement_delay_ms
        options = VoiceOptions(
            speech_eagerness=self._live_settings.speech_eagerness,
            delegation={
                "type": "client",
                "acknowledgement_delay_ms": delay_ms,
            },
        )
        voice_agent = VoiceAgent(
            self._live_thread,
            model=self._live_settings.model,
            voice=self._live_settings.voice,
            instructions=instructions,
            announcements=announcements,
            provider_options=options,
            client=openai,
        )
        backend = LiveTurns(
            voice_agent,
            transport=self._live_settings.transport,
            speech_start_timeout_seconds=self._speech_start_timeout_seconds,
            announcement_voice=self._announcement_voice,
            on_speech=self._on_speech,
        )
        scope.effect(backend.close)
        scope.provide(VoiceBackend, backend)


async def attach_live(live_thread: LiveThread, session_id: str) -> VoiceResult:
    announcements = Announcements(approval="")
    async with _live_client() as openai:
        voice_agent = VoiceAgent(
            live_thread, announcements=announcements, client=openai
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
    credentials = Credentials(_env_file=".env")  # pyright: ignore[reportCallIssue] -- pydantic-settings reads the key from the environment
    return AsyncOpenAI(
        api_key=credentials.api_key.get_secret_value(), timeout=15, max_retries=0
    )
