from collections.abc import Callable

import numpy as np

from cara.extensions.echo_cancellation import PlaybackReference, ReferenceAligner
from cara.extensions.echo_cancellation import reference as reference_module

_SAMPLE_RATE = 8_000
_CHUNK_SAMPLES = 800


def test_finds_playback_without_a_latency_estimate(
    pcm: Callable[..., bytes],
) -> None:
    rng = np.random.default_rng(7)
    playback = rng.integers(-12_000, 12_001, 3 * _SAMPLE_RATE, dtype=np.int16)
    reference = _reference(playback)
    aligner = _aligner(reference)
    heard_start = 13_600

    references = [
        aligner.read(pcm(*playback[start : start + _CHUNK_SAMPLES]))
        for start in range(
            heard_start, heard_start + 4 * _CHUNK_SAMPLES, _CHUNK_SAMPLES
        )
    ]

    # In the middle of a playback one window is not enough to be sure. The
    # lock follows once a window with entirely new audio agrees.
    assert references[0] == bytes(len(references[0]))
    assert references[-1] == pcm(
        *playback[heard_start + 3 * _CHUNK_SAMPLES : heard_start + 4 * _CHUNK_SAMPLES]
    )
    assert aligner.is_aligned


def test_holds_the_direct_path_of_voiced_playback_in_a_reverberant_room(
    voice: Callable[[int, int], np.ndarray],
) -> None:
    # Voiced speech correlates with itself one pitch period on, and a room
    # that reverberates more than it transmits directly puts the strongest
    # plain correlation on a reflection. Neither may move the reference.
    sample_rate, chunk, delay = 16_000, 1_280, 400
    playback = np.round(voice(5, 6) * 32_768).astype("<i2")
    rng = np.random.default_rng(3)
    tail = rng.standard_normal(4_800) * 10 ** (-3 * np.arange(4_800) / 4_800)
    room = np.zeros(delay + tail.size)
    room[delay:] = 1.6 * tail / np.linalg.norm(tail)
    room[delay] += 1.0
    heard = np.convolve(playback, room)[: 5 * sample_rate]
    microphone = np.clip(0.3 * heard, -32_768, 32_767).astype("<i2")
    reference = PlaybackReference(sample_rate)
    reference.start_playback()
    reference.write(playback.tobytes())
    aligner = ReferenceAligner(reference)

    far_end = b"".join(
        aligner.read(microphone[start : start + chunk].tobytes())
        for start in range(0, microphone.size, chunk)
    )

    silent = bytes(2 * chunk)
    locked = next(
        position
        for position in range(0, len(far_end), 2 * chunk)
        if far_end[position : position + 2 * chunk] != silent
    )
    # One uninterrupted run of the playback, leading the direct sound by the
    # default 20 ms of filter headroom.
    lead = 320
    source = 2 * (locked // 2 - delay + lead)
    assert locked < 2 * sample_rate
    assert (
        far_end[locked:] == playback.tobytes()[source : source + len(far_end) - locked]
    )


def test_tracks_from_the_matched_sample_position(
    pcm: Callable[..., bytes],
) -> None:
    rng = np.random.default_rng(11)
    playback = rng.integers(-10_000, 10_001, 4 * _SAMPLE_RATE, dtype=np.int16)
    reference = _reference(playback)
    aligner = _aligner(reference)
    heard_start = 20_000

    references = [
        aligner.read(pcm(*playback[start : start + _CHUNK_SAMPLES]))
        for start in range(
            heard_start, heard_start + 5 * _CHUNK_SAMPLES, _CHUNK_SAMPLES
        )
    ]

    assert references[-1] == pcm(
        *playback[heard_start + 4 * _CHUNK_SAMPLES : heard_start + 5 * _CHUNK_SAMPLES]
    )


def test_does_not_align_unrelated_near_end_speech(
    pcm: Callable[..., bytes],
) -> None:
    rng = np.random.default_rng(19)
    reference = _reference(
        rng.integers(-12_000, 12_001, 3 * _SAMPLE_RATE, dtype=np.int16)
    )
    aligner = _aligner(reference)
    unrelated = rng.integers(-12_000, 12_001, 2 * _CHUNK_SAMPLES, dtype=np.int16)

    aligner.read(pcm(*unrelated[:_CHUNK_SAMPLES]))
    result = aligner.read(pcm(*unrelated[_CHUNK_SAMPLES:]))

    assert result == bytes(len(result))
    assert not aligner.is_aligned


def test_new_playback_invalidates_the_previous_alignment(
    pcm: Callable[..., bytes],
) -> None:
    rng = np.random.default_rng(23)
    playback = rng.integers(-12_000, 12_001, 3 * _SAMPLE_RATE, dtype=np.int16)
    reference = _reference(playback)
    aligner = _aligner(reference)
    for start in range(0, 2 * _CHUNK_SAMPLES, _CHUNK_SAMPLES):
        aligner.read(pcm(*playback[start : start + _CHUNK_SAMPLES]))
    assert aligner.is_aligned

    reference.start_playback()

    result = aligner.read(bytes(_CHUNK_SAMPLES * 2))
    assert result == bytes(len(result))
    assert not aligner.is_aligned


def test_reports_playback_that_dominates_the_microphone(
    pcm: Callable[..., bytes],
) -> None:
    rng = np.random.default_rng(29)
    playback = rng.integers(-12_000, 12_001, 3 * _SAMPLE_RATE, dtype=np.int16)
    aligner = _aligner(_reference(playback))
    heard_start = 9_600

    for start in range(heard_start, heard_start + 3 * _CHUNK_SAMPLES, _CHUNK_SAMPLES):
        aligner.read(pcm(*playback[start : start + _CHUNK_SAMPLES]))

    assert aligner.echo_confidence > 0.9


def test_playback_shares_the_microphone_with_a_speaking_user(
    pcm: Callable[..., bytes],
) -> None:
    rng = np.random.default_rng(31)
    playback = rng.integers(-12_000, 12_001, 3 * _SAMPLE_RATE, dtype=np.int16)
    aligner = _aligner(_reference(playback))
    heard_start = 9_600

    confidences = []
    for start in range(heard_start, heard_start + 4 * _CHUNK_SAMPLES, _CHUNK_SAMPLES):
        echo = playback[start : start + _CHUNK_SAMPLES].astype(np.int64)
        user = rng.integers(-12_000, 12_001, _CHUNK_SAMPLES, dtype=np.int64)
        heard = np.clip(echo + user, -32_768, 32_767).astype(np.int16)
        aligner.read(pcm(*heard))
        confidences.append(aligner.echo_confidence)

    # The echo is still found, but no longer explains the whole window.
    assert aligner.is_aligned
    assert 0.5 < max(confidences) < 0.9


def test_recovers_from_an_alignment_that_stopped_matching(
    pcm: Callable[..., bytes],
) -> None:
    rng = np.random.default_rng(37)
    playback = rng.integers(-12_000, 12_001, 6 * _SAMPLE_RATE, dtype=np.int16)
    aligner = _aligner(_reference(playback))

    for start in range(0, 3 * _CHUNK_SAMPLES, _CHUNK_SAMPLES):
        aligner.read(pcm(*playback[start : start + _CHUNK_SAMPLES]))
    assert aligner.is_aligned

    # Playback jumps far beyond the tracking window, as a buffering network
    # speaker does. The old lock can never explain these samples again.
    jumped = 4 * _SAMPLE_RATE
    references = [
        aligner.read(pcm(*playback[start : start + _CHUNK_SAMPLES]))
        for start in range(jumped, jumped + 5 * _CHUNK_SAMPLES, _CHUNK_SAMPLES)
    ]

    assert aligner.echo_confidence > 0.9
    assert references[-1] == pcm(
        *playback[jumped + 4 * _CHUNK_SAMPLES : jumped + 5 * _CHUNK_SAMPLES]
    )


def test_keeps_the_alignment_across_a_pause_in_the_playback(
    pcm: Callable[..., bytes],
) -> None:
    rng = np.random.default_rng(43)
    playback = rng.integers(-12_000, 12_001, 6 * _SAMPLE_RATE, dtype=np.int16)
    silence = 2 * _SAMPLE_RATE
    playback[silence : silence + _SAMPLE_RATE] = 0
    aligner = _aligner(_reference(playback))

    confidences = []
    for start in range(0, 6 * _SAMPLE_RATE - _CHUNK_SAMPLES, _CHUNK_SAMPLES):
        aligner.read(pcm(*playback[start : start + _CHUNK_SAMPLES]))
        confidences.append(aligner.echo_confidence)
        assert aligner.is_aligned or start < _CHUNK_SAMPLES

    # The pause is reported as no echo without costing the alignment.
    assert min(confidences) == 0.0
    assert aligner.echo_confidence > 0.9


def test_reports_no_playback_while_the_room_is_on_its_own(
    pcm: Callable[..., bytes],
) -> None:
    rng = np.random.default_rng(41)
    reference = _reference(
        rng.integers(-12_000, 12_001, 3 * _SAMPLE_RATE, dtype=np.int16)
    )
    aligner = _aligner(reference)
    unrelated = rng.integers(-12_000, 12_001, 3 * _CHUNK_SAMPLES, dtype=np.int16)

    for start in range(0, 3 * _CHUNK_SAMPLES, _CHUNK_SAMPLES):
        aligner.read(pcm(*unrelated[start : start + _CHUNK_SAMPLES]))

    assert aligner.echo_confidence < 0.5


def _reference(samples: np.ndarray) -> PlaybackReference:
    reference = PlaybackReference(_SAMPLE_RATE)
    reference.start_playback()
    reference.write(samples.astype("<i2").tobytes())
    return reference


def test_finished_playback_only_matches_during_the_room_tail(
    monkeypatch, clock
) -> None:
    playback = np.random.default_rng(39).integers(-10000, 10000, 8000, dtype="<i2")
    reference = _reference(playback)
    aligner = _aligner(reference)
    monkeypatch.setattr(reference_module, "monotonic", clock)
    reference.finish_playback()
    aligner.read(playback[:1600].tobytes())
    assert aligner.echo_confidence > 0.9

    clock.now += 1
    heard = playback[1600:3200].tobytes()
    assert aligner.read(heard) == bytes(len(heard))
    assert aligner.echo_confidence == 0


def _aligner(reference: PlaybackReference) -> ReferenceAligner:
    return ReferenceAligner(
        reference,
        window_seconds=0.2,
        interval_seconds=0.1,
        filter_headroom_seconds=0.0,
        min_correlation=0.5,
        analysis_sample_rate=_SAMPLE_RATE,
    )
