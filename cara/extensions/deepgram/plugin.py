from collections.abc import Sequence

from harnessed import Plugin, PluginScope
from vocalbin import AudioFormat, Encoding, LiveAudio, ports
from vocalbin.deepgram import Credentials, Transcriber, TurnDetection, Voice

from cara.speech import INCREMENTAL_TTS_FACTORY, STREAMING_STT_FACTORY


class Deepgram(Plugin):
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
        _require_model(stt_model, tts_model)
        self._stt_model = stt_model
        self._tts_model = tts_model
        self._language_hints = None if language_hints is None else tuple(language_hints)
        self._keyterms = tuple(keyterms)
        self._eot_threshold = eot_threshold
        self._eager_eot_threshold = eager_eot_threshold

    async def setup(self, scope: PluginScope) -> None:
        credentials = Credentials(_env_file=".env")  # pyright: ignore[reportCallIssue] -- pydantic-settings fills api_key from the environment
        api_key = credentials.api_key.get_secret_value()

        if self._stt_model is not None:
            turn_detection = TurnDetection(
                eot_threshold=self._eot_threshold,
                eager_eot_threshold=self._eager_eot_threshold,
            )
            transcriber = Transcriber(
                api_key=api_key,
                model=self._stt_model,
                language=self._language_hints,
                turn_detection=turn_detection,
            )
            await scope.enter(transcriber)

            def create_stt(keyterms: tuple[str, ...]) -> ports.Transcriber[LiveAudio]:
                terms = tuple(dict.fromkeys((*self._keyterms, *keyterms)))
                return transcriber.with_options(keyterms=terms)

            scope.provide(STREAMING_STT_FACTORY, create_stt)

        if self._tts_model is not None:
            voice = Voice(self._tts_model, api_key=api_key)
            await scope.enter(voice)

            def create_tts(sample_rate: int) -> ports.Voice:
                audio_format = AudioFormat(Encoding.PCM_S16LE, sample_rate)
                return voice.with_options(format=audio_format)

            scope.provide(INCREMENTAL_TTS_FACTORY, create_tts)


def _require_model(stt_model: str | None, tts_model: str | None) -> None:
    if stt_model is None and tts_model is None:
        raise ValueError("Configure a Deepgram STT or TTS model")
