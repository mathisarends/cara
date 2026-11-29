from harnessed.kernel import PluginBase, Scope, hook, needs

from cara.activation import ActivationKind, WakeWordActivationSource
from cara.activation.hooks import CollectVoiceInputs, RespondingActivation
from cara.agent import AgentStarted, Conversation
from cara.audio import AudioOutput, BufferedAudioInput
from cara.backend import VoiceBackend
from cara.backend.speech import SpeechRecognition, SpeechSynthesis
from cara.backend.spoken import SpokenTurns
from cara.barge_in import BargeInSignal, SpeechBargeIn
from cara.config import SpeechBargeInConfig
from cara.lifecycle import VoiceLifecycleEvent
from cara.lifecycle.logging_observer import LoggingObserver
from cara.lifecycle.trace import LifecycleTrace
from cara.runtime import VoiceRuntime
from cara.wakeword import WakeWordListener, WakeWordSettings


class WakeWordActivation(PluginBase):
    _audio_input = needs(BufferedAudioInput)

    def __init__(self, settings: WakeWordSettings) -> None:
        super().__init__()
        self._settings = settings

    async def setup(self, scope: Scope) -> None:
        listener = WakeWordListener(self._audio_input, settings=self._settings)
        self._source = WakeWordActivationSource(listener)
        observer = LoggingObserver(wake_word_phrase=listener.phrase)
        scope.on(VoiceLifecycleEvent, observer.on_lifecycle_event)

    @hook(CollectVoiceInputs)
    def _register(self, event: CollectVoiceInputs) -> None:
        event.activations.append(self._source)


class InterruptOnSpeech(PluginBase):
    _audio_input = needs(BufferedAudioInput)

    def __init__(self, settings: SpeechBargeInConfig) -> None:
        super().__init__()
        self._settings = settings

    async def setup(self, scope: Scope) -> None:
        self._detector = SpeechBargeIn(
            self._audio_input,
            min_level_dbfs=self._settings.min_level_dbfs,
            min_speech_probability=self._settings.min_speech_probability,
            min_speech_seconds=self._settings.min_speech_seconds,
            max_echo_confidence=self._settings.max_echo_confidence,
        )

    @hook(CollectVoiceInputs)
    def _register(self, event: CollectVoiceInputs) -> None:
        event.interruptions.append(self._detector.signals)


class InterruptOnWakeWord(PluginBase):
    @hook(RespondingActivation)
    def _interrupt(self, event: RespondingActivation) -> BargeInSignal | None:
        activation = event.activation
        if (
            activation.kind is ActivationKind.WAKE_WORD
            and activation.sequence is not None
        ):
            return BargeInSignal(activation.sequence)
        return None


class SpokenConversation(PluginBase):
    _conversation = needs(Conversation)
    _audio_input = needs(BufferedAudioInput)
    _recognition = needs(SpeechRecognition)
    _synthesis = needs(SpeechSynthesis)

    def __init__(self, speech_start_timeout: float) -> None:
        super().__init__()
        self._speech_start_timeout = speech_start_timeout

    async def setup(self, scope: Scope) -> None:
        backend = SpokenTurns(
            self._audio_input.format,
            self._recognition,
            self._synthesis,
            self._conversation,
            self._speech_start_timeout,
        )
        scope.effect(backend.close)
        scope.provide(VoiceBackend, backend)


class VoiceTurns(PluginBase):
    _audio_input = needs(BufferedAudioInput)
    _audio_output = needs(AudioOutput)
    _backend = needs(VoiceBackend)

    def __init__(self, *, max_echo_confidence: float = 0.5) -> None:
        super().__init__()
        self._max_echo_confidence = max_echo_confidence

    async def setup(self, scope: Scope) -> None:
        self._scope = scope
        trace = LifecycleTrace()
        scope.on(VoiceLifecycleEvent, trace.on_lifecycle_event)

    @hook(AgentStarted)
    async def _listen(self, event: AgentStarted) -> None:
        runtime = VoiceRuntime(
            backend=self._backend,
            audio_input=self._audio_input,
            audio_output=self._audio_output,
            max_echo_confidence=self._max_echo_confidence,
            scope=self._scope,
        )
        await runtime.run()
