from typing import override

from harnessed import Plugin, PluginScope, hook, needs

from cara.audio import MICROPHONE_BUFFERS
from cara.voice import (
    ActivationKind,
    BargeInSignal,
    CollectVoiceInputs,
    RespondingActivation,
)

from .speech import SpeechBargeIn


class InterruptOnSpeech(Plugin):
    _microphones = needs(MICROPHONE_BUFFERS)

    @override
    async def setup(self, scope: PluginScope) -> None:
        self._detectors = [
            SpeechBargeIn(frames, microphone=name)
            for name, frames in self._microphones.items()
        ]

    @hook(CollectVoiceInputs)
    def _register(self, event: CollectVoiceInputs) -> None:
        event.interruptions.extend(detector.signals for detector in self._detectors)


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
