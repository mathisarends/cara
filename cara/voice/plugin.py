from harnessed import Plugin, PluginScope, hook, needs, tool
from harnessed.tools import ToolError

from cara.agent import AgentStarted, ProactivePrompts
from cara.audio import MICROPHONE_BUFFERS, AudioOutput
from cara.situation import RoomRouting, Whereabouts

from .activation import ProactivePromptActivations
from .backends import VoiceBackend
from .hooks import CollectVoiceInputs
from .lifecycle import LifecycleTrace, VoiceLifecycleEvent
from .runtime import VoiceRuntime

_MAX_ANNOUNCEMENT_CHARACTERS = 1_000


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
        if len(message) > _MAX_ANNOUNCEMENT_CHARACTERS:
            raise ToolError(
                f"Keep an announcement within {_MAX_ANNOUNCEMENT_CHARACTERS} characters"
            )
        self._proactive_prompts.submit(message, room_id=room_id, verbatim=True)
        return f"Announcement queued for {room_id}"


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
