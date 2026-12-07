import logging
from collections.abc import Sequence

from harnessed import Plugin, PluginScope
from vocalbin.openai import Client, Credentials

from cara.speech import TURN_TRANSCRIBER

from .transcriber import OpenAITurnTranscriber

logger = logging.getLogger(__name__)


class OpenAITranscription(Plugin):
    """Write each finished turn down again with an OpenAI transcription model.

    The streaming recognizer still decides when the user has finished; this
    model only supplies the words, which it understands better.
    """

    def __init__(
        self,
        *,
        model: str,
        language: str | None = None,
        keyterms: Sequence[str] = (),
    ) -> None:
        super().__init__()
        self._model = model
        self._language = language
        self._keyterms = tuple(keyterms)

    async def setup(self, scope: PluginScope) -> None:
        credentials = Credentials(_env_file=".env")  # pyright: ignore[reportCallIssue] -- pydantic-settings fills api_key from the environment
        openai_client = Client(api_key=credentials.api_key.get_secret_value())
        await scope.enter(openai_client)
        speech_to_text = openai_client.stt(model=self._model, language=self._language)
        turn_transcriber = OpenAITurnTranscriber(speech_to_text, self._keyterms)
        scope.provide(TURN_TRANSCRIBER, turn_transcriber)
        logger.info("Writing each turn down again with %s", self._model)
