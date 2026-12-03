import numpy as np
from pywebrtc_audio import AudioProcessor

from cara.extensions.echo_cancellation.ports import EchoCanceller

from .nlms import NlmsEchoCanceller


class WebRtcEchoCanceller(EchoCanceller):
    """AEC3 with a linear echo estimate to protect a second, quieter talker."""

    def __init__(self, sample_rate: int, *, stream_delay_ms: int = 0) -> None:
        self._processor = AudioProcessor(
            sample_rate=sample_rate,
            echo_cancellation=True,
            stream_delay_ms=stream_delay_ms,
        )
        self._frame_samples = sample_rate // 100
        delay = _processing_delay(self._processor, self._frame_samples)
        self._linear_delay = np.zeros(delay, dtype=np.int16)
        self._linear_canceller = NlmsEchoCanceller(
            sample_rate, block_size=self._frame_samples, residual_leakage=0
        )
        self._near_pending = b""
        self._far_pending = b""
        self._double_talk = _DoubleTalkProtection()
        self._heard_render = False

    def process(self, near_end: bytes, far_end: bytes) -> bytes:
        if len(near_end) != len(far_end) or len(near_end) % 2:
            raise ValueError("AEC needs equal numbers of complete PCM16 samples.")
        near = self._near_pending + near_end
        far = self._far_pending + far_end
        complete = len(near) - len(near) % (2 * self._frame_samples)
        self._near_pending = near[complete:]
        self._far_pending = far[complete:]
        if not complete:
            return b""
        near, far = near[:complete], far[:complete]
        capture = np.frombuffer(near, dtype="<i2")
        render = np.frombuffer(far, dtype="<i2")
        # Until the first matched playback, the microphone carries only room
        # audio. Preserve it exactly, including before the first wake word.
        prefix = b""
        if not self._heard_render:
            active = np.flatnonzero(render)
            if not active.size:
                return near
            start = int(active[0]) // self._frame_samples * self._frame_samples
            prefix = near[: 2 * start]
            near, far = near[2 * start :], far[2 * start :]
            capture, render = capture[start:], render[start:]
            self._heard_render = True
        output = self._processor.process(capture, render)
        residual = self._linear_canceller.process(near, far)
        linear = np.frombuffer(residual, dtype="<i2")
        # Both paths must represent the same instant during a crossfade.
        timeline = np.concatenate((self._linear_delay, linear))
        delayed = timeline[: linear.size]
        self._linear_delay = timeline[linear.size :].copy()
        for start in range(0, capture.size, self._frame_samples):
            frame = slice(start, start + self._frame_samples)
            self._double_talk.apply(
                capture[frame],
                render[frame],
                linear[frame],
                delayed[frame],
                output[frame],
            )
        return prefix + output.tobytes()

    def reference_moved(self) -> None:
        # The linear filter learned the echo at the old delay. Until it has
        # proven itself again, its residual is playback, not a second talker.
        self._double_talk.distrust()

    def reset(self) -> None:
        self._near_pending = b""
        self._far_pending = b""
        self._processor.reset()
        self._linear_canceller.reset()
        self._linear_delay.fill(0)
        self._double_talk = _DoubleTalkProtection()
        self._heard_render = False


class _DoubleTalkProtection:
    """Use linear subtraction when it has learned the room and independent sound remains."""

    def __init__(self) -> None:
        self._moments = np.zeros(4)
        self._verified = False
        self._converged_frames = 0
        self._silent_frames = 0
        self._mix = 0.0

    def distrust(self) -> None:
        self._verified = False
        self._converged_frames = 0

    def apply(
        self,
        capture: np.ndarray,
        render: np.ndarray,
        linear: np.ndarray,
        delayed: np.ndarray,
        output: np.ndarray,
    ) -> None:
        near = capture.astype(float)
        residual = linear.astype(float)
        echo = near - residual
        observation = np.array(
            [near @ near, residual @ residual, echo @ echo, residual @ echo]
        )
        # About 80 ms of evidence, independent of how the caller splits PCM.
        self._moments = 0.88 * self._moments + 0.12 * observation
        near_power, residual_power, echo_power, cross = self._moments
        if near_power > 100**2 * near.size and residual_power < 0.08 * near_power:
            # Require sustained convergence (11 dB for 150 ms). A single
            # quiet residual at a syllable boundary cannot establish a path.
            self._converged_frames += 1
            if self._converged_frames >= 15:
                self._verified = True
        else:
            self._converged_frames = 0
        if np.max(np.abs(render.astype(np.int32))) > 25:
            self._silent_frames = 0
        else:
            self._silent_frames += 1
            if self._silent_frames >= 30:
                self._verified = False

        # A substantial residual that varies independently of the predicted
        # echo is evidence of double talk. AEC3 alone can gate that voice.
        # Substantial means well above what the filter leaves on its own: a
        # converged filter still slips to 8 or 10 dB on reverberation, noise
        # and loudspeaker distortion, and a threshold next to the convergence
        # test would hand exactly that playback to the listener as a voice.
        double_talk = (
            self._verified
            and echo_power > 0.12 * near_power
            and residual_power > 0.2 * near_power
            and cross**2 < 0.4**2 * residual_power * echo_power
        )
        mix = 0.5 * (self._mix + float(double_talk))
        if mix > 0.001 or self._mix > 0.001:
            fade = np.linspace(self._mix, mix, near.size)
            output[:] = fade * delayed + (1 - fade) * output
        self._mix = mix


def _processing_delay(processor: AudioProcessor, frame_samples: int) -> int:
    # AEC3 framing and its internal resamplers add rate-dependent latency.
    # Measure that digital path once, before it sees microphone audio.
    impulse = np.zeros(6 * frame_samples, dtype=np.int16)
    position = 2 * frame_samples
    impulse[position] = 8192
    response = processor.process(impulse, np.zeros_like(impulse))
    processor.reset()
    return max(0, int(np.argmax(np.abs(response))) - position)
