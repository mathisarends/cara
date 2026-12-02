import numpy as np

from cara.extensions.echo_cancellation.cancellers import WebRtcEchoCanceller


def test_fragmented_capture_matches_continuous_pcm_after_reset() -> None:
    rng = np.random.default_rng(42)
    render = rng.integers(-8000, 8000, 32_000, dtype="<i2")
    render[:641] = 0
    near = rng.integers(-2000, 2000, render.size, dtype="<i2") + render // 2
    canceller = WebRtcEchoCanceller(16_000)
    continuous = canceller.process(near.tobytes(), render.tobytes())
    canceller.process(b"\x00\x00", b"\x00\x00")
    canceller.reset()

    fragments = []
    for pos in range(0, near.size, 97):
        fragments.append(
            canceller.process(
                near[pos : pos + 97].tobytes(), render[pos : pos + 97].tobytes()
            )
        )

    assert len(continuous) == near.nbytes
    assert b"".join(fragments) == continuous


def test_room_audio_before_first_playback_is_bit_exact() -> None:
    room = np.random.default_rng(9).integers(-32000, 32000, 1600, dtype="<i2").tobytes()
    canceller = WebRtcEchoCanceller(16_000)
    assert canceller.process(room, bytes(len(room))) == room
