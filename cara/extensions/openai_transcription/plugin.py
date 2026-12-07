import logging
from collections.abc import AsyncGenerator, AsyncIterator, Sequence

from harnessed import Plugin, PluginScope, needs
from vocalbin.openai import Credentials

from cara.audio import BufferedAudioInput
from cara.speech import SPEECH_RECOGNITION, RecognitionEvent

from .recognition import RealtimeRecognition
from .settings import TurnEagerness

logger = logging.getLogger(__name__)


class OpenAITranscription(Plugin, provides=SPEECH_RECOGNITION):
    """Recognize the user's speech with an OpenAI Realtime transcription model.

    OpenAI decides when the user has finished and writes down what they said,
    so no other speech recognizer runs.
    """

    _audio_input = needs(BufferedAudioInput)

    def __init__(
        self,
        *,
        model: str,
        language: str | None = None,
        eagerness: TurnEagerness = "high",
        keyterms: Sequence[str] = (),
    ) -> None:
        super().__init__()
        self._model = model
        self._language = language
        self._eagerness: TurnEagerness = eagerness
        self._keyterms = tuple(keyterms)

    async def setup(self, scope: PluginScope) -> None:
        audio_format = self._audio_input.format
        if audio_format.channels != 1 or audio_format.sample_width != 2:
            raise ValueError("Speech recognition requires mono PCM16 input")
        credentials = Credentials(_env_file=".env")  # pyright: ignore[reportCallIssue] -- pydantic-settings fills api_key from the environment
        self._realtime_recognition = RealtimeRecognition(
            api_key=credentials.api_key.get_secret_value(),
            sample_rate=audio_format.sample_rate,
            model=self._model,
            language=self._language,
            eagerness=self._eagerness,
            keyterms=self._keyterms,
        )
        logger.info("Recognizing speech with OpenAI %s", self._model)

    def recognize(
        self, audio: AsyncIterator[bytes], *, previous_reply: str | None = None
    ) -> AsyncGenerator[RecognitionEvent]:
        return self._realtime_recognition.recognize(
            audio, previous_reply=previous_reply
        )
