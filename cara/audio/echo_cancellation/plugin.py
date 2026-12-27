from harnessed import Plugin

from cara.audio import (
    AUDIO_DEVICE_TRANSFORM,
    AudioDevices,
    AudioOutput,
    EchoPresence,
    NamedMicrophone,
    Speaker,
    SwitchableOutput,
)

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
        primary = self._cancelled(captured, reference, devices.output)
        others = tuple(
            self._cancelled(microphone, reference, devices.output)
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
        output: AudioOutput,
    ) -> NamedMicrophone:
        upstream = microphone.echo_presence
        if upstream is not None and _covers_all_speakers(upstream, output):
            return microphone
        if microphone.input.channels != 1:
            raise ValueError("Echo cancellation requires mono microphone input.")
        sample_rate = reference.sample_rate
        if microphone.input.sample_rate != sample_rate:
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
        if 8_000 <= sample_rate <= 384_000 and sample_rate % 100 == 0:
            canceller = WebRtcEchoCanceller(
                sample_rate,
                stream_delay_ms=round(alignment.filter_headroom_seconds * 1000),
            )
        else:
            canceller = NlmsEchoCanceller(sample_rate)
        filtered = EchoCancellingInput(
            microphone.input,
            aligner,
            canceller,
            upstream_echo=upstream,
            switchable_output=output if isinstance(output, SwitchableOutput) else None,
        )
        return NamedMicrophone(microphone.name, filtered, filtered)


def _covers_all_speakers(upstream: EchoPresence, output: AudioOutput) -> bool:
    match output:
        case SwitchableOutput():
            return all(upstream.cancels_echo_from(option) for option in output.options)
        case Speaker():
            return upstream.cancels_echo_from(output.settings)
        case _:
            return True
