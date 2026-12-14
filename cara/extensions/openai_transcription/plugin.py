import logging
from collections.abc import AsyncGenerator, AsyncIterator, Sequence

from harnessed import Plugin, PluginScope, needs
from vocalbin.openai import Credentials
from vocalbin.openai.realtime import Provider

from cara.audio import BufferedAudioInput
from cara.speech import SPEECH_RECOGNITION, RecognitionEvent

from .recognition import RealtimeRecognition
from .settings import OpenAITranscriptionSettings

logger = logging.getLogger(__name__)


class OpenAITranscription(Plugin, provides=SPEECH_RECOGNITION):
    """Recognize the user's speech with an OpenAI Realtime transcription model.

    OpenAI decides when the user has finished and writes down what they said,
    so no other speech recognizer runs.
    """

    _audio_input = needs(BufferedAudioInput)

    def __init__(
        self,
        transcription_settings: OpenAITranscriptionSettings,
        *,
        keyterms: Sequence[str] = (),
    ) -> None:
        super().__init__()
        self._transcription_settings = transcription_settings
        self._keyterms = tuple(keyterms)

    async def setup(self, scope: PluginScope) -> None:
        audio_format = self._audio_input.format
        if audio_format.channels != 1 or audio_format.sample_width != 2:
            raise ValueError("Speech recognition requires mono PCM16 input")
        credentials = Credentials(_env_file=".env")  # pyright: ignore[reportCallIssue] -- pydantic-settings fills api_key from the environment
        realtime_provider = Provider(api_key=credentials.api_key.get_secret_value())
        self._realtime_recognition = RealtimeRecognition(
            self._transcription_settings,
            realtime_provider=realtime_provider,
            sample_rate=audio_format.sample_rate,
            keyterms=self._keyterms,
        )
        logger.info(
            "Recognizing speech with OpenAI %s", self._transcription_settings.model
        )

    def recognize(
        self,
        audio: AsyncIterator[bytes],
        *,
        previous_reply: str | None = None,
        keyterms: tuple[str, ...] = (),
    ) -> AsyncGenerator[RecognitionEvent]:
        return self._realtime_recognition.recognize(
            audio, previous_reply=previous_reply, keyterms=keyterms
        )
