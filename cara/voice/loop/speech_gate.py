from collections import deque

from cara.audio import AudioFrame
from cara.voice.speech_detection import VoiceActivityDetector

_PRE_ROLL_SECONDS = 0.2
_MIN_PROBABILITY = 0.65
_VOICED_WINDOWS = 2
_SAMPLE_BYTES = 2


class SpeechGate:
    def __init__(
        self, detector: VoiceActivityDetector, *, wake_sequence: int | None
    ) -> None:
        self._detector = detector
        self._wake_sequence = wake_sequence
        self._window_bytes = detector.window_samples * _SAMPLE_BYTES
        self._limit = round(detector.sample_rate * _PRE_ROLL_SECONDS) * _SAMPLE_BYTES
        self._history: deque[AudioFrame] = deque()
        self._pending = bytearray()
        self._buffered = 0
        self._voiced = 0
        self._open = False
        detector.reset()

    def skip_echo(self) -> None:
        if not self._open:
            self._detector.reset()
            self._pending.clear()
            self._history.clear()
            self._buffered = 0
            self._voiced = 0

    def accept(self, frame: AudioFrame) -> tuple[AudioFrame, ...]:
        if self._open:
            return (frame,)
        if self._wake_sequence is not None and frame.sequence <= self._wake_sequence:
            return ()
        self._history.append(frame)
        self._buffered += len(frame.pcm)
        while self._buffered - len(self._history[0].pcm) >= self._limit:
            self._buffered -= len(self._history.popleft().pcm)
        self._pending.extend(frame.pcm)
        while len(self._pending) >= self._window_bytes:
            window = bytes(self._pending[: self._window_bytes])
            del self._pending[: self._window_bytes]
            probability = self._detector.speech_probability(window)
            self._voiced = self._voiced + 1 if probability >= _MIN_PROBABILITY else 0
            if self._voiced >= _VOICED_WINDOWS:
                self._open = True
                frames = tuple(self._history)
                self._history.clear()
                return frames
        return ()
