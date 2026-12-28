import numpy as np

from cara.audio import AudioFormat

_MODEL_SAMPLE_RATE = 16_000
_INT16_SCALE = 32768.0


class ModelAudioConverter:
    def __init__(self, source_format: AudioFormat) -> None:
        if source_format.sample_width != 2:
            raise ValueError("Wake word detection needs 16-bit PCM.")
        self._source_format = source_format
        self._unconsumed = np.empty(0, dtype=np.float64)
        self._unconsumed_stream_index = 0
        self._source_samples_seen = 0
        self._model_samples_produced = 0

    @property
    def source_format(self) -> AudioFormat:
        return self._source_format

    def convert(self, pcm: bytes) -> np.ndarray:
        samples = self._mono(pcm)
        if samples.size == 0:
            return np.empty(0, dtype=np.int16)
        self._unconsumed = np.concatenate((self._unconsumed, samples))
        self._source_samples_seen += samples.size
        produced_after = self._model_samples_up_to_last_source_sample()
        if produced_after == self._model_samples_produced:
            return np.empty(0, dtype=np.int16)

        stream_positions = (
            np.arange(self._model_samples_produced, produced_after, dtype=np.int64)
            * self._source_format.sample_rate
        )
        left = stream_positions // _MODEL_SAMPLE_RATE - self._unconsumed_stream_index
        right = np.minimum(left + 1, self._unconsumed.size - 1)
        right_weight = (stream_positions % _MODEL_SAMPLE_RATE) / _MODEL_SAMPLE_RATE
        interpolated = (
            self._unconsumed[left] * (1.0 - right_weight)
            + self._unconsumed[right] * right_weight
        )
        self._model_samples_produced = produced_after
        self._drop_consumed()
        scaled = np.rint(interpolated * _INT16_SCALE)
        return np.clip(scaled, -32768, 32767).astype(np.int16)

    def _mono(self, pcm: bytes) -> np.ndarray:
        channels = self._source_format.channels
        samples = np.frombuffer(pcm, dtype="<i2")
        samples = samples[: samples.size // channels * channels]
        if channels > 1:
            mono = samples.reshape(-1, channels).astype(np.float64).mean(axis=1)
        else:
            mono = samples.astype(np.float64)
        return mono / _INT16_SCALE

    def _model_samples_up_to_last_source_sample(self) -> int:
        last_source_position = (self._source_samples_seen - 1) * _MODEL_SAMPLE_RATE
        return last_source_position // self._source_format.sample_rate + 1

    def _drop_consumed(self) -> None:
        next_stream_position = (
            self._model_samples_produced * self._source_format.sample_rate
        )
        left_neighbour_of_next = next_stream_position // _MODEL_SAMPLE_RATE
        consumed = min(
            left_neighbour_of_next - self._unconsumed_stream_index,
            self._unconsumed.size,
        )
        self._unconsumed = self._unconsumed[consumed:]
        self._unconsumed_stream_index += consumed
