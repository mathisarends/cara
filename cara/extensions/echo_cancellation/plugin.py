from harnessed import Plugin

from cara.core.audio.devices import AUDIO_DEVICE_TRANSFORM, AudioDevices
from cara.extensions.echo_cancellation.alignment import ReferenceAligner
from cara.extensions.echo_cancellation.cancellers import (
    NlmsEchoCanceller,
    WebRtcEchoCanceller,
)
from cara.extensions.echo_cancellation.devices import (
    EchoCancellingInput,
    ReferenceTapOutput,
)
from cara.extensions.echo_cancellation.models import EchoCancellationSettings
from cara.extensions.echo_cancellation.reference import PlaybackReference


class EchoCancellation(Plugin, provides=AUDIO_DEVICE_TRANSFORM):
    def __init__(self, settings: EchoCancellationSettings) -> None:
        super().__init__()
        self._settings = settings

    def __call__(self, devices: AudioDevices) -> AudioDevices:
        microphone = devices.input
        if microphone.channels != 1:
            raise ValueError("Echo cancellation requires mono microphone input.")
        sample_rate = self._settings.sample_rate or microphone.sample_rate
        if microphone.sample_rate != sample_rate:
            raise ValueError(
                "Echo cancellation sample rate must match the microphone sample rate."
            )

        reference = PlaybackReference(
            sample_rate, history_seconds=self._settings.reference_history_seconds
        )
        alignment = self._settings.alignment
        aligner = ReferenceAligner(
            reference,
            window_seconds=alignment.window_seconds,
            interval_seconds=alignment.interval_seconds,
            tracking_seconds=alignment.tracking_seconds,
            filter_headroom_seconds=alignment.filter_headroom_seconds,
            min_correlation=alignment.min_correlation,
            min_level_dbfs=alignment.min_level_dbfs,
            analysis_sample_rate=alignment.analysis_sample_rate,
        )
        # AEC3 works in integer 10 ms frames. Keep the existing filter for
        # custom microphone rates outside the native processor's contract.
        if 8_000 <= sample_rate <= 384_000 and sample_rate % 100 == 0:
            canceller = WebRtcEchoCanceller(
                sample_rate,
                stream_delay_ms=round(alignment.filter_headroom_seconds * 1000),
            )
        else:
            canceller = NlmsEchoCanceller(sample_rate)
        filtered_microphone = EchoCancellingInput(microphone, aligner, canceller)
        reference_speaker = ReferenceTapOutput(devices.output, reference)
        return AudioDevices(
            filtered_microphone, reference_speaker, echo_presence=filtered_microphone
        )
