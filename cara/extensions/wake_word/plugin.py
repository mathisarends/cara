from harnessed import Plugin, PluginScope, hook, needs

from cara.audio.devices import MICROPHONE_BUFFERS
from cara.extensions.wake_word.activation import WakeWordActivationSource
from cara.extensions.wake_word.listener import WakeWordListener
from cara.extensions.wake_word.models import WakeWordSettings
from cara.voice.hooks import CollectVoiceInputs
from cara.voice.lifecycle import VoiceLifecycleEvent
from cara.voice.lifecycle.logging_observer import LoggingObserver


class WakeWordActivation(Plugin):
    _microphones = needs(MICROPHONE_BUFFERS)

    def __init__(self, settings: WakeWordSettings) -> None:
        super().__init__()
        self._settings = settings

    async def setup(self, scope: PluginScope) -> None:
        self._sources = []
        for name, microphone in self._microphones.items():
            listener = WakeWordListener(microphone, settings=self._settings)
            source = WakeWordActivationSource(listener, name)
            self._sources.append(source)
        observer = LoggingObserver(wake_word_phrase=listener.phrase)
        scope.on(VoiceLifecycleEvent, observer.on_lifecycle_event)

    @hook(CollectVoiceInputs)
    def _register(self, event: CollectVoiceInputs) -> None:
        event.activations.extend(self._sources)
