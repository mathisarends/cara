from harnessed import Plugin, PluginScope, hook, needs

from cara.audio import MICROPHONE_BUFFERS
from cara.voice import CollectVoiceInputs
from cara.voice.lifecycle import LoggingObserver, VoiceLifecycleEvent

from .activation import WakeWordActivationSource
from .listener import WakeWordListener
from .models import WakeWordSettings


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
