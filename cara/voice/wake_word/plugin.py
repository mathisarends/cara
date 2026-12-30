from harnessed import Plugin, PluginScope, hook, needs

from cara.audio import MICROPHONE_BUFFERS
from cara.voice import CollectVoiceInputs
from cara.voice.lifecycle import LoggingObserver, VoiceLifecycleEvent

from .activation import WakeWordActivationSource
from .listener import WakeWordListener
from .nearest import NearestMicrophone
from .switchable import SwitchableWakeWord


class WakeWordActivation(Plugin):
    _microphones = needs(MICROPHONE_BUFFERS)

    def __init__(self, switchable_wake_word: SwitchableWakeWord) -> None:
        super().__init__()
        self._switchable_wake_word = switchable_wake_word

    async def setup(self, scope: PluginScope) -> None:
        listeners = {
            name: WakeWordListener(
                microphone, switchable_wake_word=self._switchable_wake_word
            )
            for name, microphone in self._microphones.items()
        }
        prominences = {
            name: listener.prominence for name, listener in listeners.items()
        }
        nearest_microphone = NearestMicrophone(prominences)
        self._sources = [
            WakeWordActivationSource(listener, name, nearest_microphone)
            for name, listener in listeners.items()
        ]
        observer = LoggingObserver(wake_word_phrase=self._phrase)
        scope.on(VoiceLifecycleEvent, observer.on_lifecycle_event)

    @hook(CollectVoiceInputs)
    def _register(self, event: CollectVoiceInputs) -> None:
        event.activations.extend(self._sources)

    def _phrase(self) -> str:
        return self._switchable_wake_word.settings.wake_word.phrase
