import hashlib
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from threading import Lock

import numpy as np

from cara.speech import SpeakerMatch
from cara.speech.silero import SileroVoiceActivityDetector

MODEL_FILENAME = "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
DATABASE_FILENAME = "voices.sqlite3"


def verify_model(path: Path) -> None:
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != _MODEL_SHA256:
            raise ValueError(f"Unexpected speaker model checksum: {path}")


_MODEL_SHA256 = "98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5"


class LocalSpeakerRecognizer:
    """Compare speech with normalized, locally enrolled speaker embeddings."""

    def __init__(self, directory: Path) -> None:
        import sherpa_onnx  # pyright: ignore[reportMissingImports] -- the optional "speakers" extra

        model = directory / MODEL_FILENAME
        verify_model(model)
        settings = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(model), num_threads=2, provider="cpu"
        )
        self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(settings)
        self._voice_detector = SileroVoiceActivityDetector()
        self._database = directory / DATABASE_FILENAME
        self._inference_lock = Lock()

    def _embedding(self, pcm: bytes) -> np.ndarray | None:
        # A cancelled turn's worker can briefly overlap the next turn.
        with self._inference_lock:
            self._voice_detector.reset()
            width = self._voice_detector.window_samples * 2
            voiced = bytearray()
            for offset in range(0, len(pcm) - width + 1, width):
                window = pcm[offset : offset + width]
                if self._voice_detector.speech_probability(window) >= 0.5:
                    voiced.extend(window)
            if len(voiced) < 16_000 * 2:
                return None
            samples = np.frombuffer(voiced, dtype="<i2").astype(np.float32) / 32768
            stream = self._extractor.create_stream()
            stream.accept_waveform(sample_rate=16_000, waveform=samples)
            stream.input_finished()
            embedding = np.asarray(self._extractor.compute(stream), dtype="<f4")
            return _normalized(embedding)

    def enroll(self, name: str, recordings: Iterable[bytes]) -> None:
        if not name.strip():
            raise ValueError("A speaker name is required")
        vectors = []
        for pcm in recordings:
            vector = self._embedding(pcm)
            if vector is None:
                raise ValueError(
                    "Each recording needs at least one second of clear speech"
                )
            vectors.append(vector)
        if not vectors:
            raise ValueError("At least one recording is required")
        template = _normalized(np.mean(vectors, axis=0))
        with closing(sqlite3.connect(self._database)) as database, database:
            database.execute(
                "CREATE TABLE IF NOT EXISTS voices (name TEXT PRIMARY KEY, embedding BLOB NOT NULL)"
            )
            database.execute(
                "INSERT INTO voices VALUES (?, ?)",
                (name.strip(), template.astype("<f4").tobytes()),
            )

    def identify(self, pcm: bytes) -> SpeakerMatch:
        if not self._database.is_file():
            return SpeakerMatch()
        vector = self._embedding(pcm)
        if vector is None:
            return SpeakerMatch()
        with closing(sqlite3.connect(self._database)) as database:
            scores = [
                (float(vector @ np.frombuffer(blob, dtype="<f4")), name)
                for name, blob in database.execute("SELECT name, embedding FROM voices")
            ]
        if not scores:
            return SpeakerMatch()
        scores.sort(reverse=True)
        similarity, name = scores[0]
        if similarity < 0.60 or (len(scores) > 1 and similarity - scores[1][0] < 0.08):
            return SpeakerMatch(similarity=similarity)
        return SpeakerMatch(name, similarity)


def _normalized(vector: np.ndarray) -> np.ndarray:
    norm = np.linalg.norm(vector)
    if not np.isfinite(norm) or norm == 0:
        raise ValueError("Invalid speaker embedding")
    return vector / norm
