from harnessed import Plugin, PluginScope, hook, needs, observes

from cara.core.agent import AgentStarted, Conversation
from cara.core.audio import AudioOutput, BufferedAudioInput
from cara.core.speech import SPEECH_RECOGNITION, SPEECH_SYNTHESIS
from cara.core.speech.ports import SPEAKER_RECOGNITION
from cara.core.voice.lifecycle import VoiceLifecycleEvent
from cara.core.voice.lifecycle.trace import LifecycleTrace
from cara.core.voice.runtime import VoiceRuntime
from cara.core.voice.spoken import VoiceBackend
from cara.core.voice.spoken.turns import SpokenTurns


class SpokenConversation(Plugin):
    _conversation = needs(Conversation)
    _audio_input = needs(BufferedAudioInput)
    _recognition = needs(SPEECH_RECOGNITION)
    _speaker_recognizer = observes(SPEAKER_RECOGNITION)
    _synthesis = needs(SPEECH_SYNTHESIS)

    def __init__(self, speech_start_timeout: float) -> None:
        super().__init__()
        self._speech_start_timeout = speech_start_timeout

    async def setup(self, scope: PluginScope) -> None:
        backend = SpokenTurns(
            self._audio_input.format,
            self._recognition,
            self._synthesis,
            self._conversation,
            self._speech_start_timeout,
            speaker_recognizer=self._speaker_recognizer,
        )
        scope.effect(backend.close)
        scope.provide(VoiceBackend, backend)


class VoiceTurns(Plugin):
    _audio_input = needs(BufferedAudioInput)
    _audio_output = needs(AudioOutput)
    _backend = needs(VoiceBackend)

    def __init__(self, *, max_echo_confidence: float = 0.5) -> None:
        super().__init__()
        self._max_echo_confidence = max_echo_confidence

    async def setup(self, scope: PluginScope) -> None:
        trace = LifecycleTrace()
        scope.on(VoiceLifecycleEvent, trace.on_lifecycle_event)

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
