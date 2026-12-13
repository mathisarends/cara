from harnessed import Plugin, PluginScope, hook, needs

from cara.audio import MICROPHONE_BUFFERS
from cara.voice import CollectVoiceInputs
from cara.voice.lifecycle import LoggingObserver, VoiceLifecycleEvent

from .activation import WakeWordActivationSource
from .listener import WakeWordListener
from .switchable import SwitchableWakeWord


class WakeWordActivation(Plugin):
    """Wake Cara on every microphone with the wake word currently selected."""

    _microphones = needs(MICROPHONE_BUFFERS)

    def __init__(self, switchable_wake_word: SwitchableWakeWord) -> None:
        super().__init__()
        self._switchable_wake_word = switchable_wake_word

    async def setup(self, scope: PluginScope) -> None:
        self._sources = []
        for name, microphone in self._microphones.items():
            listener = WakeWordListener(
                microphone, switchable_wake_word=self._switchable_wake_word
            )
            source = WakeWordActivationSource(listener, name)
            self._sources.append(source)
        observer = LoggingObserver(wake_word_phrase=self._phrase)
        scope.on(VoiceLifecycleEvent, observer.on_lifecycle_event)

    @hook(CollectVoiceInputs)
    def _register(self, event: CollectVoiceInputs) -> None:
        event.activations.extend(self._sources)

    def _phrase(self) -> str:
        return self._switchable_wake_word.settings.wake_word.phrase
