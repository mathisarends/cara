import asyncio
import threading
import warnings
from pathlib import Path

from openwakeword.model import Model

from cara.audio import AudioFormat

from .catalog import WakeWord
from .model_audio import ModelAudioConverter


class WakeWordDetector:
    def __init__(self, wake_word: WakeWord, *, threshold: float) -> None:
        model_path = wake_word.model_path
        self._wake_word = wake_word
        self._threshold = threshold
        self._score_name = model_path.stem
        self._model = _load_ignoring_onnxruntime_provider_warnings(model_path)
        self._model_lock = threading.Lock()
        self._model_audio_converter: ModelAudioConverter | None = None

    @property
    def wake_word(self) -> WakeWord:
        return self._wake_word

    async def detect(self, pcm: bytes, audio_format: AudioFormat) -> float | None:
        return await asyncio.to_thread(self._detection_score, pcm, audio_format)

    def reset(self) -> None:
        with self._model_lock:
            self._model.reset()
            self._model_audio_converter = None

    def _detection_score(self, pcm: bytes, audio_format: AudioFormat) -> float | None:
        with self._model_lock:
            samples = self._converter_for(audio_format).convert(pcm)
            if samples.size == 0:
                return None
            scores_by_model = self._model.predict(samples)
            if not isinstance(scores_by_model, dict):
                raise TypeError("openWakeWord returned timings instead of scores")
            score = float(scores_by_model[self._score_name])
            if score < self._threshold:
                return None
            self._model.reset()
            return score

    def _converter_for(self, audio_format: AudioFormat) -> ModelAudioConverter:
        converter = self._model_audio_converter
        if converter is None or converter.source_format != audio_format:
            converter = ModelAudioConverter(audio_format)
            self._model_audio_converter = converter
        return converter


def _load_ignoring_onnxruntime_provider_warnings(model_path: Path) -> Model:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return Model(wakeword_model_paths=[str(model_path)])
