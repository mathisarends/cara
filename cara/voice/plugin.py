from collections.abc import Callable

from harnessed import Plugin, PluginScope, hook, needs, observes, tool
from harnessed.models import UserMessage
from harnessed.tools import ToolError

from cara.agent import AgentStarted, LiveThread, ProactivePrompts
from cara.audio import MICROPHONE_BUFFERS, AudioOutput, BufferedAudioInput
from cara.situation import RoomRouting, VoiceOrigin, Whereabouts
from cara.speech import SPEAKER_RECOGNITION, SPEECH_RECOGNITION, SPEECH_SYNTHESIS

from .acknowledgement import ACKNOWLEDGE
from .activation import ProactivePromptActivations
from .fast_path import COMMAND_RECOGNITION, CollectCommands, CommandCatalog, CommandRule
from .hooks import (
    CollectVoiceInputs,
    InterruptionNotice,
    SpokenReply,
    interruption_notice,
)
from .lifecycle import LifecycleTrace, VoiceLifecycleEvent
from .recording import VOICE_RECORDER
from .runtime import VoiceRuntime
from .spoken import SpokenTurns, TurnRecognition, VoiceBackend
from .turn_taking import EarlyResponse


class RoomAnnouncements(Plugin):
    _proactive_prompts = needs(ProactivePrompts)

    def __init__(self, room_routing: RoomRouting) -> None:
        super().__init__()
        self._room_routing = room_routing

    @tool(
        description="Queue this exact spoken message in a room after the "
        "current conversation."
    )
    async def announce_in_room(self, room_id: str, message: str) -> str:
        try:
            self._room_routing.speech_output(room_id)
        except ValueError as error:
            raise ToolError(str(error)) from error
        if not message.strip():
            raise ToolError("An announcement needs a message")
        self._proactive_prompts.submit(message, room_id=room_id, verbatim=True)
        return f"Announcement queued for {room_id}"


class SpokenConversation(Plugin):
    _live_thread = needs(LiveThread)
    _audio_input = needs(BufferedAudioInput)
    _recognition = needs(SPEECH_RECOGNITION)
    _command_recognition = observes(COMMAND_RECOGNITION)
    _speaker_recognizer = observes(SPEAKER_RECOGNITION)
    _acknowledge = observes(ACKNOWLEDGE)
    _synthesis = needs(SPEECH_SYNTHESIS)
    _recorder = observes(VOICE_RECORDER)

    def __init__(
        self,
        speech_start_timeout_seconds: float,
        *,
        early_response: EarlyResponse = EarlyResponse.OFF,
        command_rules: Callable[[], tuple[CommandRule, ...]] = tuple,
        on_speech: Callable[[VoiceOrigin], None] | None = None,
    ) -> None:
        super().__init__()
        self._speech_start_timeout_seconds = speech_start_timeout_seconds
        self._early_response = early_response
        self._command_rules = command_rules
        self._on_speech = on_speech

    async def setup(self, scope: PluginScope) -> None:
        recognition = TurnRecognition(
            self._recognition,
            self._audio_input.format,
            self._speech_start_timeout_seconds,
            speaker_recognizer=self._speaker_recognizer,
            commands_for=self._commands_for,
            command_recognition=self._command_recognition,
        )
        backend = SpokenTurns(
            recognition,
            self._synthesis,
            self._live_thread,
            acknowledge=self._acknowledge,
            early_response=self._early_response,
            recorder=self._recorder,
            notice_interruption=self._notice_interruption,
            on_speech=self._on_speech,
        )
        scope.effect(backend.close)
        scope.provide(VoiceBackend, backend)

    async def _commands_for(self, room_id: str | None) -> CommandCatalog:
        catalog = CommandCatalog()
        rules = self._command_rules()
        event = CollectCommands(room_id, catalog, rules)
        await self.scope.dispatch(event)
        return catalog

    async def _notice_interruption(self, reply: SpokenReply) -> UserMessage | None:
        notice = InterruptionNotice(reply)
        return await self.scope.dispatch(
            notice, default=lambda: interruption_notice(reply)
        )


class VoiceTurns(Plugin):
    _microphones = needs(MICROPHONE_BUFFERS)
    _audio_output = needs(AudioOutput)
    _backend = needs(VoiceBackend)
    _proactive_prompts = needs(ProactivePrompts)

    def __init__(
        self,
        *,
        max_echo_confidence: float = 0.5,
        room_routing: RoomRouting | None = None,
        whereabouts: Whereabouts | None = None,
    ) -> None:
        super().__init__()
        self._max_echo_confidence = max_echo_confidence
        self._room_routing = room_routing
        self._whereabouts = whereabouts

    async def setup(self, scope: PluginScope) -> None:
        trace = LifecycleTrace()
        scope.on(VoiceLifecycleEvent, trace.on_lifecycle_event)

    @hook(CollectVoiceInputs)
    def _register(self, event: CollectVoiceInputs) -> None:
        activations = ProactivePromptActivations(self._proactive_prompts)
        event.activations.append(activations)

    @hook(AgentStarted)
    async def _listen(self, _event: AgentStarted) -> None:
        runtime = VoiceRuntime(
            backend=self._backend,
            audio_input=self._microphones,
            room_routing=self._room_routing,
            audio_output=self._audio_output,
            max_echo_confidence=self._max_echo_confidence,
            scope=self.scope,
        )
        if self._whereabouts is None:
            await runtime.run()
            return
        unsubscribe = self._whereabouts.subscribe(runtime.follow)
        try:
            await runtime.run()
        finally:
            unsubscribe()
