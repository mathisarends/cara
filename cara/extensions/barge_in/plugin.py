from harnessed import Plugin, PluginScope, hook, needs

from cara.core.audio import BufferedAudioInput
from cara.core.voice.activation import ActivationKind
from cara.core.voice.hooks import (
    BargeInSignal,
    CollectVoiceInputs,
    RespondingActivation,
)
from cara.extensions.barge_in.speech import SpeechBargeIn


class InterruptOnSpeech(Plugin):
    _audio_input = needs(BufferedAudioInput)

    def __init__(
        self,
        *,
        min_level_dbfs: float,
        min_speech_probability: float,
        min_speech_seconds: float,
        max_echo_confidence: float,
    ) -> None:
        super().__init__()
        self._min_level_dbfs = min_level_dbfs
        self._min_speech_probability = min_speech_probability
        self._min_speech_seconds = min_speech_seconds
        self._max_echo_confidence = max_echo_confidence

    async def setup(self, scope: PluginScope) -> None:
        self._detector = SpeechBargeIn(
            self._audio_input,
            min_level_dbfs=self._min_level_dbfs,
            min_speech_probability=self._min_speech_probability,
            min_speech_seconds=self._min_speech_seconds,
            max_echo_confidence=self._max_echo_confidence,
        )

    @hook(CollectVoiceInputs)
    def _register(self, event: CollectVoiceInputs) -> None:
        event.interruptions.append(self._detector.signals)


class InterruptOnWakeWord(Plugin):
    @hook(RespondingActivation)
    def _interrupt(self, event: RespondingActivation) -> BargeInSignal | None:
        activation = event.activation
        if (
            activation.kind is ActivationKind.WAKE_WORD
            and activation.sequence is not None
        ):
            return BargeInSignal(activation.sequence)
        return None
