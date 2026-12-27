import numpy as np
from pywebrtc_audio import AudioProcessor

from cara.audio.echo_cancellation.ports import EchoCanceller

from .nlms import NlmsEchoCanceller

_FRAMES_PER_SECOND = 100


class WebRtcEchoCanceller(EchoCanceller):
    def __init__(self, sample_rate: int, *, stream_delay_ms: int = 0) -> None:
        self._processor = AudioProcessor(
            sample_rate=sample_rate,
            echo_cancellation=True,
            stream_delay_ms=stream_delay_ms,
        )
        self._frame_samples = sample_rate // _FRAMES_PER_SECOND
        delay = _measured_processing_delay(self._processor, self._frame_samples)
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
        room_before_playback = b""
        if not self._heard_render:
            active = np.flatnonzero(render)
            if not active.size:
                return near
            start = int(active[0]) // self._frame_samples * self._frame_samples
            room_before_playback = near[: 2 * start]
            near, far = near[2 * start :], far[2 * start :]
            capture, render = capture[start:], render[start:]
            self._heard_render = True
        output = self._processor.process(capture, render)
        residual = self._linear_canceller.process(near, far)
        linear = np.frombuffer(residual, dtype="<i2")
        timeline = np.concatenate((self._linear_delay, linear))
        delayed = timeline[: linear.size]
        self._linear_delay = timeline[linear.size :].copy()
        for start in range(0, capture.size, self._frame_samples):
            frame = slice(start, start + self._frame_samples)
            self._double_talk.apply(
                capture[frame],
                render[frame],
                linear[frame],
                delayed=delayed[frame],
                output=output[frame],
            )
        return room_before_playback + output.tobytes()

    def reference_moved(self) -> None:
        self._double_talk.distrust()

    def reset(self) -> None:
        self._near_pending = b""
        self._far_pending = b""
        self._processor.reset()
        self._linear_canceller.reset()
        self._linear_delay.fill(0)
        self._double_talk = _DoubleTalkProtection()
        self._heard_render = False


_EVIDENCE_KEPT_PER_FRAME = 0.88
_AUDIBLE_RMS = 100
_CONVERGED_RESIDUAL_SHARE = 0.08
_CONVERGED_AFTER_FRAMES = round(0.15 * _FRAMES_PER_SECOND)
_SILENT_RENDER_PEAK = 25
_UNVERIFIED_AFTER_SILENT_FRAMES = round(0.3 * _FRAMES_PER_SECOND)
_NOTICEABLE_ECHO_SHARE = 0.12
_SECOND_TALKER_RESIDUAL_SHARE = 0.2
_INDEPENDENT_OF_ECHO_CORRELATION = 0.4
_MIN_SPEECH_MIX = 0.01
_CONTINUING_SPEECH_SHARE = 0.0005
_NEW_SPEECH_SHARE = 0.01
_UNVERIFIED_SPEECH_SHARE = 0.03


class _DoubleTalkProtection:
    def __init__(self) -> None:
        self._moments = np.zeros(5)
        self._frames_since_shift = 0
        self._verified = False
        self._converged_frames = 0
        self._silent_frames = 0
        self._mix = 0.0

    def distrust(self) -> None:
        self._verified = False
        self._converged_frames = 0
        self._frames_since_shift = 0

    def apply(
        self,
        capture: np.ndarray,
        render: np.ndarray,
        linear: np.ndarray,
        *,
        delayed: np.ndarray,
        output: np.ndarray,
    ) -> None:
        near = capture.astype(float)
        residual = linear.astype(float)
        echo = near - residual
        native = output.astype(float)
        observation = np.array(
            [
                near @ near,
                residual @ residual,
                echo @ echo,
                residual @ echo,
                native @ native,
            ]
        )
        self._moments = (
            _EVIDENCE_KEPT_PER_FRAME * self._moments
            + (1 - _EVIDENCE_KEPT_PER_FRAME) * observation
        )
        near_power, residual_power, echo_power, cross, output_power = self._moments
        self._frames_since_shift += 1
        audible = near_power > _AUDIBLE_RMS**2 * near.size
        if audible and residual_power < _CONVERGED_RESIDUAL_SHARE * near_power:
            self._converged_frames += 1
            if self._converged_frames >= _CONVERGED_AFTER_FRAMES:
                self._verified = True
        else:
            self._converged_frames = 0
        if np.max(np.abs(render.astype(np.int32))) > _SILENT_RENDER_PEAK:
            self._silent_frames = 0
        else:
            self._silent_frames += 1
            if self._silent_frames >= _UNVERIFIED_AFTER_SILENT_FRAMES:
                self._verified = False

        if self._mix > _MIN_SPEECH_MIX:
            required_share = _CONTINUING_SPEECH_SHARE
        elif self._verified:
            required_share = _NEW_SPEECH_SHARE
        else:
            required_share = _UNVERIFIED_SPEECH_SHARE
        native_hears_speech = (
            self._frames_since_shift >= _CONVERGED_AFTER_FRAMES
            and output_power > required_share * near_power
        )
        independent_voice = (
            echo_power > _NOTICEABLE_ECHO_SHARE * near_power
            and residual_power > _SECOND_TALKER_RESIDUAL_SHARE * near_power
            and cross**2
            < _INDEPENDENT_OF_ECHO_CORRELATION**2 * residual_power * echo_power
        )
        mix = 0.5 * (self._mix + float(native_hears_speech and independent_voice))
        if mix > 0.001 or self._mix > 0.001:
            fade = np.linspace(self._mix, mix, near.size)
            output[:] = fade * delayed + (1 - fade) * output
        self._mix = mix


def _measured_processing_delay(processor: AudioProcessor, frame_samples: int) -> int:
    impulse = np.zeros(6 * frame_samples, dtype=np.int16)
    position = 2 * frame_samples
    impulse[position] = 8192
    response = processor.process(impulse, np.zeros_like(impulse))
    processor.reset()
    return max(0, int(np.argmax(np.abs(response))) - position)
