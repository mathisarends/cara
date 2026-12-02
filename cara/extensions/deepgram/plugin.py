from harnessed import Plugin, PluginScope
from vocalbin import IncrementalTextToSpeech, StreamingSpeechToText
from vocalbin.deepgram import Client, Credentials

from cara.core.speech.ports import INCREMENTAL_TTS_FACTORY, STREAMING_STT_FACTORY


class Deepgram(Plugin):
    def __init__(
        self,
        *,
        stt_model: str | None = None,
        tts_model: str | None = None,
        language_hints: list[str] | None = None,
    ) -> None:
        super().__init__()
        if stt_model is None and tts_model is None:
            raise ValueError("Configure a Deepgram STT or TTS model")
        self._stt_model = stt_model
        self._tts_model = tts_model
        self._language_hints = None if language_hints is None else language_hints.copy()

    async def setup(self, scope: PluginScope) -> None:
        credentials = Credentials(_env_file=".env")
        deepgram_client = Client(api_key=credentials.api_key.get_secret_value())
        await scope.enter(deepgram_client)

        if (stt_model := self._stt_model) is not None:

            def create_stt(sample_rate: int) -> StreamingSpeechToText:
                return deepgram_client.streaming_stt(
                    model=stt_model,
                    sample_rate=sample_rate,
                    language_hints=self._language_hints,
                )

            scope.provide(STREAMING_STT_FACTORY, create_stt)

        if (tts_model := self._tts_model) is not None:

            def create_tts(sample_rate: int) -> IncrementalTextToSpeech:
                return deepgram_client.tts(
                    model=tts_model,
                    sample_rate=sample_rate,
                    flush_on="chunk",
                )

            scope.provide(INCREMENTAL_TTS_FACTORY, create_tts)
