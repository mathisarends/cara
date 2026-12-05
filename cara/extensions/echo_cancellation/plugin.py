from harnessed import Plugin

from cara.audio import AUDIO_DEVICE_TRANSFORM, AudioDevices, AudioInput, NamedMicrophone

from .alignment import ReferenceAligner
from .cancellers import (
    NlmsEchoCanceller,
    WebRtcEchoCanceller,
)
from .devices import (
    EchoCancellingInput,
    ReferenceTapOutput,
)
from .models import EchoCancellationSettings
from .reference import PlaybackReference


class EchoCancellation(Plugin, provides=AUDIO_DEVICE_TRANSFORM):
    def __init__(self, settings: EchoCancellationSettings) -> None:
        super().__init__()
        self._settings = settings

    def __call__(self, devices: AudioDevices) -> AudioDevices:
        sample_rate = self._settings.sample_rate or devices.input.sample_rate
        reference = PlaybackReference(
            sample_rate, history_seconds=self._settings.reference_history_seconds
        )
        captured = NamedMicrophone(
            devices.microphone_name, devices.input, devices.echo_presence
        )
        primary = self._cancelled(captured, reference, sample_rate)
        others = tuple(
            self._cancelled(microphone, reference, sample_rate)
            for microphone in devices.additional_microphones
        )
        reference_speaker = ReferenceTapOutput(devices.output, reference)
        return AudioDevices(
            primary.input,
            reference_speaker,
            primary.echo_presence,
            primary.name,
            others,
        )

    def _cancelled(
        self,
        microphone: NamedMicrophone,
        reference: PlaybackReference,
        sample_rate: int,
    ) -> NamedMicrophone:
        # A microphone that already reports its echo was cleaned where it was
        # captured; this host cannot know what the speaker next to it played.
        if microphone.echo_presence is not None:
            return microphone
        filtered = self._filter(microphone.input, reference, sample_rate)
        return NamedMicrophone(microphone.name, filtered, filtered)

    def _filter(
        self, microphone: AudioInput, reference: PlaybackReference, sample_rate: int
    ) -> EchoCancellingInput:
        if microphone.channels != 1:
            raise ValueError("Echo cancellation requires mono microphone input.")
        if microphone.sample_rate != sample_rate:
            raise ValueError(
                "Echo cancellation sample rate must match the microphone sample rate."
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
        return EchoCancellingInput(microphone, aligner, canceller)
