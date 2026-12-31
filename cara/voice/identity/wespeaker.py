import hashlib
from pathlib import Path
from urllib.request import urlopen

import numpy as np
from sherpa_onnx import SpeakerEmbeddingExtractor, SpeakerEmbeddingExtractorConfig

_MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speaker-recongition-models/wespeaker_en_voxceleb_resnet34.onnx"
)
_SHA256 = "6928c40c3b5c695352998c261cb6f2250c4e52a991e324c0f63c2e10fe7c31f8"


class WeSpeaker:
    def __init__(self, directory: Path) -> None:
        path = directory / "wespeaker.onnx"
        _check_model(path.read_bytes())
        settings = SpeakerEmbeddingExtractorConfig(model=str(path), num_threads=1)
        self._extractor = SpeakerEmbeddingExtractor(settings)

    @staticmethod
    def install(directory: Path) -> None:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / "wespeaker.onnx"
        if not path.exists():
            with urlopen(_MODEL_URL, timeout=60) as response:
                data = response.read(27_000_000)
            _check_model(data)
            path.write_bytes(data)

    def encode(self, pcm: bytes) -> list[float]:
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        stream = self._extractor.create_stream()
        stream.accept_waveform(16_000, samples)
        stream.input_finished()
        if not self._extractor.is_ready(stream):
            raise ValueError("Not enough speech for voice identification")
        return list(self._extractor.compute(stream))


def _check_model(data: bytes) -> None:
    if hashlib.sha256(data).hexdigest() != _SHA256:
        raise ValueError("Unexpected WeSpeaker model checksum")
