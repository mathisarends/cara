from collections.abc import Callable

from harnessed import Plugin, PluginScope, needs
from harnessed.integrations.openai_live import (
    Announcements,
    VoiceAgent,
    VoiceInstructions,
)
from openai import AsyncOpenAI
from vocalbin.openai import Credentials

from cara.agent import LiveThread
from cara.situation import VoiceOrigin
from cara.voice import reply_language_instruction
from cara.voice.spoken import VoiceBackend

from .settings import OpenAILiveSettings
from .turns import AnnouncementVoice, LiveTurns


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
        credentials = Credentials(_env_file=".env")  # pyright: ignore[reportCallIssue] -- pydantic-settings reads the key from the environment
        openai = AsyncOpenAI(
            api_key=credentials.api_key.get_secret_value(), timeout=15, max_retries=0
        )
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
        voice_agent = VoiceAgent(
            self._live_thread,
            model=self._live_settings.model,
            voice=self._live_settings.voice,
            instructions=instructions,
            announcements=announcements,
            client=openai,
        )
        backend = LiveTurns(
            voice_agent,
            speech_start_timeout_seconds=self._speech_start_timeout_seconds,
            announcement_voice=self._announcement_voice,
            on_speech=self._on_speech,
        )
        scope.effect(backend.close)
        scope.provide(VoiceBackend, backend)
