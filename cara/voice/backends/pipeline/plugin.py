from collections.abc import Callable

from harnessed import Plugin, PluginScope, needs, observes
from harnessed.models import UserMessage

from cara.agent import LiveThread
from cara.audio import BufferedAudioInput
from cara.situation import VoiceOrigin
from cara.speech import SPEAKER_RECOGNITION, SPEECH_RECOGNITION, SPEECH_SYNTHESIS
from cara.voice import (
    EarlyResponse,
    InterruptionNotice,
    SpokenReply,
    interruption_notice,
)
from cara.voice.acknowledgements import ACKNOWLEDGE
from cara.voice.backends import VoiceBackend
from cara.voice.recordings import VOICE_RECORDER

from .recognition import TurnRecognition
from .turns import SpokenTurns


class SpokenConversation(Plugin):
    _live_thread = needs(LiveThread)
    _audio_input = needs(BufferedAudioInput)
    _recognition = needs(SPEECH_RECOGNITION)
    _speaker_recognizer = observes(SPEAKER_RECOGNITION)
    _acknowledge = observes(ACKNOWLEDGE)
    _synthesis = needs(SPEECH_SYNTHESIS)
    _recorder = observes(VOICE_RECORDER)

    def __init__(
        self,
        speech_start_timeout_seconds: float,
        *,
        early_response: EarlyResponse = EarlyResponse.OFF,
        on_speech: Callable[[VoiceOrigin], None] | None = None,
    ) -> None:
        super().__init__()
        self._speech_start_timeout_seconds = speech_start_timeout_seconds
        self._early_response = early_response
        self._on_speech = on_speech

    async def setup(self, scope: PluginScope) -> None:
        recognition = TurnRecognition(
            self._recognition,
            self._audio_input.format,
            self._speech_start_timeout_seconds,
            speaker_recognizer=self._speaker_recognizer,
        )
        backend = SpokenTurns(
            recognition,
            self._synthesis,
            self._live_thread,
            acknowledge=self._acknowledge,
            early_response=self._early_response,
            recorder=self._recorder,
            notice_interruption=self._notice_interruption,
            on_speech=self._on_speech,
        )
        scope.effect(backend.close)
        scope.provide(VoiceBackend, backend)

    async def _notice_interruption(self, reply: SpokenReply) -> UserMessage | None:
        notice = InterruptionNotice(reply)
        return await self.scope.dispatch(
            notice, default=lambda: interruption_notice(reply)
        )
