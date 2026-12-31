from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field


class VoiceIdSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    name: str = Field(
        min_length=1, max_length=60, pattern=r"^[\p{L}][\p{L}\p{M} .'-]*$"
    )
    threshold: float = Field(default=0.6, gt=0, le=1)
    passkey: bool = False


class VoiceProfile:
    def __init__(self, reference: Sequence[float]) -> None:
        self._reference = _normalize(reference)

    @classmethod
    def enroll(cls, examples: Sequence[Sequence[float]]) -> Self:
        if len(examples) < 3:
            raise ValueError("Provide at least three voice samples")
        vectors = [_normalize(example) for example in examples]
        return cls(np.mean(vectors, axis=0).tolist())

    @classmethod
    def load(cls, directory: Path) -> Self:
        path = directory / "profile.npy"
        if not path.is_file():
            raise ValueError("Enroll first with python -m cara.voice.identity enroll")
        reference = np.load(path, allow_pickle=False)
        return cls(reference.tolist())

    def save(self, directory: Path) -> None:
        path = directory / "profile.npy"
        with path.open("xb") as target:
            np.save(target, self._reference, allow_pickle=False)

    def similarity(self, sample: Sequence[float]) -> float:
        return float(self._reference @ _normalize(sample))

    def verifier(
        self, settings: VoiceIdSettings, encode: Callable[[bytes], Sequence[float]]
    ) -> Callable[[bytes], str | None]:
        def identify(pcm: bytes) -> str | None:
            score = self.similarity(encode(pcm))
            return settings.name if score >= settings.threshold else None

        return identify


def _normalize(values: Sequence[float]) -> np.ndarray:
    vector = np.asarray(values, dtype=np.float64)
    if vector.shape != (256,):
        raise ValueError("Expected a 256-dimensional WeSpeaker embedding")
    norm = np.linalg.norm(vector)
    if not np.isfinite(norm) or norm == 0:
        raise ValueError("Invalid voice embedding")
    return vector / norm
