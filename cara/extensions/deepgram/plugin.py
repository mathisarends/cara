from collections.abc import Sequence

from harnessed import Plugin, PluginScope
from vocalbin import IncrementalTextToSpeech, StreamingSpeechToText
from vocalbin.deepgram import Client, Credentials

from cara.speech import INCREMENTAL_TTS_FACTORY, STREAMING_STT_FACTORY


class Deepgram(Plugin):
    """Provide Deepgram Flux recognition and Aura or Flux synthesis.

    ``eot_threshold`` is how confident Flux must be that the user finished
    speaking before it ends the turn. With ``eager_eot_threshold``, Flux also
    reports a likely end of turn at that lower confidence, which the voice layer
    can use to prepare its answer early.
    """

    def __init__(
        self,
        *,
        stt_model: str | None = None,
        tts_model: str | None = None,
        language_hints: Sequence[str] | None = None,
        keyterms: Sequence[str] = (),
        eot_threshold: float | None = None,
        eager_eot_threshold: float | None = None,
    ) -> None:
        super().__init__()
        if stt_model is None and tts_model is None:
            raise ValueError("Configure a Deepgram STT or TTS model")
        self._stt_model = stt_model
        self._tts_model = tts_model
        self._language_hints = None if language_hints is None else list(language_hints)
        self._keyterms = list(keyterms) or None
        self._eot_threshold = eot_threshold
        self._eager_eot_threshold = eager_eot_threshold

    async def setup(self, scope: PluginScope) -> None:
        credentials = Credentials(_env_file=".env")  # pyright: ignore[reportCallIssue] -- pydantic-settings fills api_key from the environment
        deepgram_client = Client(api_key=credentials.api_key.get_secret_value())
        await scope.enter(deepgram_client)

        if (stt_model := self._stt_model) is not None:

            def create_stt(
                sample_rate: int, keyterms: tuple[str, ...]
            ) -> StreamingSpeechToText:
                terms = list(dict.fromkeys([*(self._keyterms or ()), *keyterms]))
                return deepgram_client.streaming_stt(
                    model=stt_model,
                    sample_rate=sample_rate,
                    language_hints=self._language_hints,
                    keyterms=terms or None,
                    eot_threshold=self._eot_threshold,
                    eager_eot_threshold=self._eager_eot_threshold,
                )

            scope.provide(STREAMING_STT_FACTORY, create_stt)

        if (tts_model := self._tts_model) is not None:
            # Flux streams as text arrives. Each flush ends a synthesis turn.
            flush_on = "end" if tts_model.startswith("flux-") else "chunk"

            def create_tts(sample_rate: int) -> IncrementalTextToSpeech:
                return deepgram_client.tts(
                    model=tts_model,
                    sample_rate=sample_rate,
                    flush_on=flush_on,
                )

            scope.provide(INCREMENTAL_TTS_FACTORY, create_tts)
