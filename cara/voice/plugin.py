from harnessed import Plugin, PluginScope, hook, needs, observes

from cara.agent import AgentStarted, Conversation, ProactivePrompts
from cara.audio import AudioOutput, BufferedAudioInput
from cara.speech import SPEECH_RECOGNITION, SPEECH_SYNTHESIS
from cara.speech.ports import SPEAKER_RECOGNITION
from cara.voice.acknowledgement import ACKNOWLEDGE
from cara.voice.activation import ProactivePromptActivations
from cara.voice.hooks import CollectVoiceInputs
from cara.voice.lifecycle import VoiceLifecycleEvent
from cara.voice.lifecycle.trace import LifecycleTrace
from cara.voice.runtime import VoiceRuntime
from cara.voice.spoken import VoiceBackend
from cara.voice.spoken.turns import SpokenTurns


class SpokenConversation(Plugin):
    _conversation = needs(Conversation)
    _audio_input = needs(BufferedAudioInput)
    _recognition = needs(SPEECH_RECOGNITION)
    _speaker_recognizer = observes(SPEAKER_RECOGNITION)
    _acknowledge = observes(ACKNOWLEDGE)
    _synthesis = needs(SPEECH_SYNTHESIS)

    def __init__(self, speech_start_timeout_seconds: float) -> None:
        super().__init__()
        self._speech_start_timeout_seconds = speech_start_timeout_seconds

    async def setup(self, scope: PluginScope) -> None:
        backend = SpokenTurns(
            self._audio_input.format,
            self._recognition,
            self._synthesis,
            self._conversation,
            self._speech_start_timeout_seconds,
            speaker_recognizer=self._speaker_recognizer,
            acknowledge=self._acknowledge,
        )
        scope.effect(backend.close)
        scope.provide(VoiceBackend, backend)


class VoiceTurns(Plugin):
    """Run the voice session, including the turns the assistant starts itself."""

    _audio_input = needs(BufferedAudioInput)
    _audio_output = needs(AudioOutput)
    _backend = needs(VoiceBackend)
    _proactive_prompts = needs(ProactivePrompts)

    def __init__(self, *, max_echo_confidence: float = 0.5) -> None:
        super().__init__()
        self._max_echo_confidence = max_echo_confidence

    async def setup(self, scope: PluginScope) -> None:
        trace = LifecycleTrace()
        scope.on(VoiceLifecycleEvent, trace.on_lifecycle_event)

    @hook(CollectVoiceInputs)
    def _register(self, event: CollectVoiceInputs) -> None:
        activations = ProactivePromptActivations(self._proactive_prompts)
        event.activations.append(activations)

    @hook(AgentStarted)
    async def _listen(self, event: AgentStarted) -> None:
        runtime = VoiceRuntime(
            backend=self._backend,
            audio_input=self._audio_input,
            audio_output=self._audio_output,
            max_echo_confidence=self._max_echo_confidence,
            scope=self.scope,
        )
        await runtime.run()
