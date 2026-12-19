from dataclasses import dataclass
from time import monotonic

_BYTES_PER_SAMPLE = 2
# How long room reflections of finished playback can still reach the microphone.
_ROOM_REFLECTION_SECONDS = 0.5


@dataclass(frozen=True, slots=True)
class ReferenceSnapshot:
    generation: int
    first_sample: int
    pcm: bytes


class PlaybackReference:
    """Retains the PCM sent to one playback, indexed by sample position."""

    def __init__(self, sample_rate: int = 24_000, *, history_seconds: float = 8.0):
        if sample_rate <= 0:
            raise ValueError("sample_rate must be positive")
        if history_seconds <= 0:
            raise ValueError("history_seconds must be positive")
        self._sample_rate = sample_rate
        self._capacity = max(1, round(history_seconds * sample_rate))
        self._generation = 0
        self._first_sample = 0
        self._pcm = bytearray()
        self._expires_at: float | None = None

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def history_seconds(self) -> float:
        return self._capacity / self._sample_rate

    @property
    def has_recent_playback(self) -> bool:
        return bool(self._pcm) and (
            self._expires_at is None or monotonic() < self._expires_at
        )

    def start_playback(self) -> None:
        self._expires_at = None
        self._generation += 1
        self._first_sample = 0
        self._pcm.clear()

    def finish_playback(self) -> None:
        # Allow the device buffer and room reflections to decay, then stop
        # looking for old syllables in a new user's speech.
        self._expires_at = monotonic() + _ROOM_REFLECTION_SECONDS

    def write(self, chunk: bytes) -> None:
        if len(chunk) % _BYTES_PER_SAMPLE:
            raise ValueError("Reference PCM must contain complete samples.")
        if chunk:
            self._expires_at = None
        self._pcm.extend(chunk)
        excess = len(self._pcm) // _BYTES_PER_SAMPLE - self._capacity
        if excess <= 0:
            return
        del self._pcm[: excess * _BYTES_PER_SAMPLE]
        self._first_sample += excess

    def read(self, start_sample: int, sample_count: int) -> bytes:
        if sample_count < 0:
            raise ValueError("sample_count must not be negative")
        result = bytearray(sample_count * _BYTES_PER_SAMPLE)
        source_start = max(start_sample, self._first_sample)
        source_end = min(
            start_sample + sample_count,
            self._first_sample + len(self._pcm) // _BYTES_PER_SAMPLE,
        )
        if source_end <= source_start:
            return bytes(result)

        source_offset = source_start - self._first_sample
        destination_offset = source_start - start_sample
        copied = source_end - source_start
        result[
            destination_offset * _BYTES_PER_SAMPLE : (destination_offset + copied)
            * _BYTES_PER_SAMPLE
        ] = self._pcm[
            source_offset * _BYTES_PER_SAMPLE : (source_offset + copied)
            * _BYTES_PER_SAMPLE
        ]
        return bytes(result)

    def snapshot(self) -> ReferenceSnapshot:
        return ReferenceSnapshot(
            generation=self._generation,
            first_sample=self._first_sample,
            pcm=bytes(self._pcm),
        )
