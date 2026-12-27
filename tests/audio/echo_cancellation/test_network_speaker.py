from collections.abc import Callable
from unittest.mock import patch

import numpy as np
import pytest
from doubles import RecordingAudioOutput, StreamingAudioInput

from cara.audio import AudioDevices
from cara.audio.echo_cancellation import (
    EchoCancellation,
    EchoCancellationSettings,
    devices as echo_devices,
    reference as echo_reference,
)

_RATE = 16_000
_CHUNK = 1_280
_PAUSE_AT = 40 * _CHUNK


class _NetworkSpeaker(RecordingAudioOutput):
    _gap_listener: Callable[[bytes], None] | None = None
    active_at: float | None = None

    @property
    def playout_started_at(self) -> float | None:
        return self.active_at

    def set_gap_listener(self, listener: Callable[[bytes], None] | None) -> None:
        self._gap_listener = listener

    def fill_gap(self, samples: int) -> None:
        if self._gap_listener is not None:
            self._gap_listener(bytes(2 * samples))


def _pcm(samples: np.ndarray) -> bytes:
    return np.clip(samples * 32768, -32768, 32767).astype("<i2").tobytes()


async def _capture(
    playback: np.ndarray,
    microphone: np.ndarray,
    *,
    gap_samples: int = 0,
    reported_start: float | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    hardware_input = StreamingAudioInput()
    speaker = _NetworkSpeaker()
    hardware = AudioDevices(hardware_input, speaker)
    settings = EchoCancellationSettings()
    transform = EchoCancellation(settings)
    devices = transform(hardware)
    assert devices.echo_presence is not None
    await devices.input.start()
    await devices.output.start(sample_rate=_RATE, channels=1)
    capture = devices.input.stream_chunks()
    cleaned = []
    confidence = []
    speech_burst = 5 * _CHUNK
    with (
        patch.object(echo_devices, "monotonic", lambda: pos / _RATE),
        patch.object(echo_reference, "monotonic", lambda: (pos + _CHUNK) / _RATE),
    ):
        for pos in range(0, microphone.size, _CHUNK):
            if reported_start is not None and (pos + _CHUNK) / _RATE >= reported_start:
                speaker.active_at = reported_start
            if gap_samples and pos == _PAUSE_AT:
                speaker.fill_gap(gap_samples)
            if pos % speech_burst == 0:
                await devices.output.play_chunk(
                    _pcm(playback[pos : pos + speech_burst])
                )
            hardware_input.emit(_pcm(microphone[pos : pos + _CHUNK]))
            chunk = await anext(capture)
            cleaned.append(np.frombuffer(chunk, dtype="<i2").astype(float) / 32768)
            confidence.append(devices.echo_presence.echo_confidence)
    hardware_input.emit(None)
    assert await anext(capture, None) is None
    await devices.input.stop()
    await devices.output.stop()
    return np.concatenate(cleaned), np.array(confidence)


def _reduction_db(original: np.ndarray, cleaned: np.ndarray) -> float:
    return float(
        20
        * np.log10(
            (np.linalg.norm(original) + 1e-12) / (np.linalg.norm(cleaned) + 1e-12)
        )
    )


@pytest.mark.parametrize(
    ("delay_seconds", "reported_start"),
    [(0.0, None), (0.4, None), (0.435, None), (0.435, 0.4), (0.4, 0.1), (0.4, 0.7)],
)
async def test_cancels_the_first_syllable_without_waiting_for_a_full_window(
    voice: Callable[[int, int], np.ndarray],
    delay_seconds: float,
    reported_start: float | None,
) -> None:
    playback = voice(17, 2)
    delay = round(delay_seconds * _RATE)
    microphone = _room_echo(playback, delay)
    cleaned, _ = await _capture(playback, microphone, reported_start=reported_start)

    opening = slice(delay, delay + 5 * _CHUNK)
    reduction = _reduction_db(microphone[opening], cleaned[opening])
    assert reduction > 25, f"{reduction=:.1f} dB"


async def test_cancels_speech_immediately_after_a_network_speaker_fills_a_gap(
    voice: Callable[[int, int], np.ndarray],
) -> None:
    playback = voice(17, 6)
    delay = round(0.4 * _RATE)
    gap = round(0.32 * _RATE)
    rendered = np.insert(playback, _PAUSE_AT, np.zeros(gap))
    microphone = _room_echo(rendered, delay)
    cleaned, _ = await _capture(playback, microphone, gap_samples=gap)

    resumed = _PAUSE_AT + delay + gap
    next_words = slice(resumed, resumed + round(0.65 * _RATE))
    reduction = _reduction_db(microphone[next_words], cleaned[next_words])
    assert reduction > 25, f"{reduction=:.1f} dB"


def _room_echo(rendered: np.ndarray, delay: int) -> np.ndarray:
    room = np.zeros(1504)
    room[[31, 170, 489, 1060, 1503]] = [0.68, -0.38, 0.28, 0.13, -0.08]
    delayed = np.pad(rendered, (delay, 0))[: rendered.size]
    echo = np.convolve(delayed, room)[: rendered.size]
    rng = np.random.default_rng(42)
    return echo + rng.normal(0, 0.0007, echo.size)


async def test_a_change_in_room_reflections_does_not_restore_suppressed_echo(
    voice: Callable[[int, int], np.ndarray],
) -> None:
    playback = voice(11, 7)
    direct = np.roll(playback, 6400)
    microphone = 0.8 * direct + 0.32 * np.roll(playback, 6580)
    microphone[:6580] = 0
    changed = (
        0.6 * direct - 0.45 * np.roll(playback, 6580) + 0.25 * np.roll(playback, 6980)
    )
    microphone[4 * _RATE :] = changed[4 * _RATE :]
    cleaned, _ = await _capture(playback, microphone)

    after_change = slice(4 * _RATE, 6 * _RATE)
    reduction = _reduction_db(microphone[after_change], cleaned[after_change])
    assert reduction > 20, f"{reduction=:.1f} dB"


@pytest.mark.parametrize(
    ("delay", "drift_ppm", "jump", "clip"),
    [
        (0.25, 0, 0, 1.0),
        (1.85, 140, 0.38, 0.24),
        (0.74, -110, -0.21, 0.30),
    ],
)
async def test_tracks_buffering_clock_drift_and_loudspeaker_distortion(
    voice: Callable[[int, int], np.ndarray],
    delay: float,
    drift_ppm: int,
    jump: float,
    clip: float,
) -> None:
    playback = voice(17, 12)
    time = np.arange(playback.size, dtype=np.float64)
    position = time * (1 + drift_ppm * 1e-6) - _RATE * delay
    position[6 * _RATE :] -= jump * _RATE
    rendered = np.interp(
        position, time, np.clip(playback, -clip, clip), left=0, right=0
    )
    microphone = _room_echo(rendered, delay=0)
    cleaned, _ = await _capture(playback, microphone)

    segments = [slice(start * _RATE, (start + 2) * _RATE) for start in (4, 9)]
    reductions = [
        _reduction_db(microphone[segment], cleaned[segment]) for segment in segments
    ]
    assert min(reductions) > 15


async def test_double_talk_survives_cancellation_and_the_default_voice_gate(
    voice: Callable[[int, int], np.ndarray],
) -> None:
    playback = voice(11, 10)
    echo = 0.8 * np.roll(playback, 8721) + 0.32 * np.roll(playback, 9103)
    echo[:9103] = 0
    speech = 0.6 * voice(23, 10)
    speech[: 5 * _RATE] = 0
    cleaned, confidence = await _capture(playback, echo + speech, reported_start=0.52)

    segment = slice(6 * _RATE, 9 * _RATE)
    gain, correlation = _gain_and_correlation(cleaned, speech, segment)
    admitted = np.mean(
        confidence[segment.start // _CHUNK : segment.stop // _CHUNK] < 0.5
    )

    assert gain > 0.6, f"{gain=:.2f}"
    assert correlation > 0.80, f"{correlation=:.2f}"
    assert admitted > 0.90, f"{admitted=:.0%}"


async def test_a_voice_is_not_taken_for_playback_the_microphone_never_hears(
    voice: Callable[[int, int], np.ndarray],
) -> None:
    playback = voice(11, 10)
    speech = 0.6 * voice(23, 10)
    rng = np.random.default_rng(5)
    microphone = speech + rng.normal(0, 0.0007, speech.size)
    cleaned, confidence = await _capture(playback, microphone, reported_start=0.4)

    segment = slice(2 * _RATE, 9 * _RATE)
    gain, correlation = _gain_and_correlation(cleaned, speech, segment)
    admitted = np.mean(
        confidence[segment.start // _CHUNK : segment.stop // _CHUNK] < 0.5
    )

    assert gain > 0.9, f"{gain=:.2f}"
    assert correlation > 0.95, f"{correlation=:.2f}"
    assert admitted > 0.97, f"{admitted=:.0%}"


def _gain_and_correlation(
    cleaned: np.ndarray, speech: np.ndarray, segment: slice
) -> tuple[float, float]:
    wanted = speech[segment]
    max_filter_delay = 320
    search = cleaned[segment.start - max_filter_delay : segment.stop + max_filter_delay]
    size = 1 << (search.size + wanted.size - 1).bit_length()
    spectrum = np.fft.rfft(search, size) * np.fft.rfft(wanted, size).conj()
    matches = np.fft.irfft(spectrum, size)[: search.size - wanted.size + 1]
    offset = int(np.argmax(matches))
    aligned = search[offset : offset + wanted.size]
    gain = (aligned @ wanted) / (wanted @ wanted)
    correlation = (aligned @ wanted) / (
        np.linalg.norm(aligned) * np.linalg.norm(wanted)
    )
    return float(gain), float(correlation)
