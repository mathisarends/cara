from harnessed import Plugin, PluginScope, hook, needs

from cara.core.audio import BufferedAudioInput
from cara.core.voice.hooks import CollectVoiceInputs
from cara.core.voice.lifecycle import VoiceLifecycleEvent
from cara.core.voice.lifecycle.logging_observer import LoggingObserver
from cara.extensions.wake_word.activation import WakeWordActivationSource
from cara.extensions.wake_word.listener import WakeWordListener
from cara.extensions.wake_word.models import WakeWordSettings


class WakeWordActivation(Plugin):
    _audio_input = needs(BufferedAudioInput)

    def __init__(self, settings: WakeWordSettings) -> None:
        super().__init__()
        self._settings = settings

    async def setup(self, scope: PluginScope) -> None:
        listener = WakeWordListener(self._audio_input, settings=self._settings)
        self._source = WakeWordActivationSource(listener)
        observer = LoggingObserver(wake_word_phrase=listener.phrase)
        scope.on(VoiceLifecycleEvent, observer.on_lifecycle_event)

    @hook(CollectVoiceInputs)
    def _register(self, event: CollectVoiceInputs) -> None:
        event.activations.append(self._source)
