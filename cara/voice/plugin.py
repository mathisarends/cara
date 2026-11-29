from harnessed.kernel import PluginBase, Scope, hook, needs

from cara.agent import AgentStarted, Conversation
from cara.audio import AudioOutput, BufferedAudioInput
from cara.speech.ports import SpeechRecognition, SpeechSynthesis
from cara.voice.lifecycle import VoiceLifecycleEvent
from cara.voice.lifecycle.trace import LifecycleTrace
from cara.voice.runtime import VoiceRuntime
from cara.voice.spoken import VoiceBackend
from cara.voice.spoken.turns import SpokenTurns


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
