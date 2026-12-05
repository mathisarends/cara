"""Exercise the same device transform and echo gate used with Sonos playback."""

import asyncio
from collections.abc import Callable
from unittest.mock import patch

import numpy as np
import pytest
from doubles import RecordingAudioOutput, StreamingAudioInput

from cara.audio import AudioDevices
from cara.extensions.echo_cancellation import EchoCancellation, EchoCancellationSettings
from cara.extensions.echo_cancellation import devices as echo_devices

_RATE = 16_000
_CHUNK = 1_280


def _pcm(samples: np.ndarray) -> bytes:
    return np.clip(samples * 32768, -32768, 32767).astype("<i2").tobytes()


async def _capture(
    playback: np.ndarray, microphone: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    hardware_input = StreamingAudioInput()
    speaker = RecordingAudioOutput()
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
    with patch.object(echo_devices, "monotonic", lambda: pos / _RATE):
        for pos in range(0, microphone.size, _CHUNK):
            # TTS delivers bursts of 400 ms while capture advances in 80 ms chunks.
            if pos % (5 * _CHUNK) == 0:
                await devices.output.play_chunk(_pcm(playback[pos : pos + 5 * _CHUNK]))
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
    ("delay", "drift_ppm", "jump", "clip"),
    [
        (0.25, 0, 0, 1.0),
        (1.85, 140, 0.38, 0.24),
        (0.74, -110, -0.21, 0.30),
    ],
)
def test_tracks_buffering_clock_drift_and_loudspeaker_distortion(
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
    room = np.zeros(1504)
    room[[31, 170, 489, 1060, 1503]] = [0.68, -0.38, 0.28, 0.13, -0.08]
    echo = np.convolve(rendered, room)[: time.size]
    rng = np.random.default_rng(42)
    microphone = echo + rng.normal(0, 0.0007, echo.size)
    cleaned, _ = asyncio.run(_capture(playback, microphone))

    for start in (4, 9):
        segment = slice(start * _RATE, (start + 2) * _RATE)
        reduction = _reduction_db(microphone[segment], cleaned[segment])
        assert reduction > 15, f"{start=} {reduction=:.1f} dB"


def test_double_talk_survives_cancellation_and_the_default_voice_gate(
    voice: Callable[[int, int], np.ndarray],
) -> None:
    playback = voice(11, 10)
    echo = 0.8 * np.roll(playback, 8721) + 0.32 * np.roll(playback, 9103)
    echo[:9103] = 0
    speech = 0.6 * voice(23, 10)
    speech[: 5 * _RATE] = 0
    cleaned, confidence = asyncio.run(_capture(playback, echo + speech))

    segment = slice(6 * _RATE, 9 * _RATE)
    gain, correlation = _survival(cleaned, speech, segment)
    admitted = np.mean(
        confidence[segment.start // _CHUNK : segment.stop // _CHUNK] < 0.5
    )

    assert gain > 0.6, f"{gain=:.2f}"
    assert correlation > 0.80, f"{correlation=:.2f}"
    assert admitted > 0.90, f"{admitted=:.0%}"


def test_a_voice_is_not_taken_for_playback_the_microphone_never_hears(
    voice: Callable[[int, int], np.ndarray],
) -> None:
    # Headphones, or a speaker in another room: the playback runs, but the
    # only sound at the microphone is someone talking.
    playback = voice(11, 10)
    speech = 0.6 * voice(23, 10)
    rng = np.random.default_rng(5)
    microphone = speech + rng.normal(0, 0.0007, speech.size)
    cleaned, confidence = asyncio.run(_capture(playback, microphone))

    segment = slice(2 * _RATE, 9 * _RATE)
    gain, correlation = _survival(cleaned, speech, segment)
    admitted = np.mean(
        confidence[segment.start // _CHUNK : segment.stop // _CHUNK] < 0.5
    )

    assert gain > 0.9, f"{gain=:.2f}"
    assert correlation > 0.95, f"{correlation=:.2f}"
    assert admitted > 0.97, f"{admitted=:.0%}"


def _survival(
    cleaned: np.ndarray, speech: np.ndarray, segment: slice
) -> tuple[float, float]:
    """How much of the near-end waveform survives, as gain and correlation.

    The native filter has a short algorithmic delay, so the waveform is
    located first. The gain keeps its absolute level.
    """
    wanted = speech[segment]
    search = cleaned[segment.start - 320 : segment.stop + 320]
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
