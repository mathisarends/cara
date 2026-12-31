from cara.voice.speech_detection import (
    SileroVoiceActivityDetector,
    VoiceActivityDetector,
)

_WINDOW_BYTES_PER_SAMPLE = 2
_SPEECH_SECONDS = 1.5
_MAX_GAP_SECONDS = 0.4


class SpeechSample:
    def __init__(self, detector: VoiceActivityDetector | None = None) -> None:
        if detector is None:
            detector = SileroVoiceActivityDetector()
        self._detector = detector
        self._window = detector.window_samples * _WINDOW_BYTES_PER_SAMPLE
        byte_rate = detector.sample_rate * _WINDOW_BYTES_PER_SAMPLE
        self._required = int(_SPEECH_SECONDS * byte_rate)
        self._max_gap = int(_MAX_GAP_SECONDS * byte_rate)
        self._pending = bytearray()
        self._speech = bytearray()
        self._gap = 0

    def add(self, pcm: bytes) -> bytes | None:
        self._pending.extend(pcm)
        while len(self._pending) >= self._window:
            window = bytes(self._pending[: self._window])
            del self._pending[: self._window]
            if self._detector.speech_probability(window) < 0.65:
                self._gap += self._window
                if self._gap >= self._max_gap:
                    self._speech.clear()
                continue
            self._gap = 0
            self._speech.extend(window)
            if len(self._speech) >= self._required:
                return bytes(self._speech)
        return None
