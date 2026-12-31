import asyncio
from collections.abc import AsyncGenerator, Generator
from contextlib import AsyncExitStack, aclosing, asynccontextmanager, contextmanager
from dataclasses import dataclass
from uuid import UUID

import pytest
from doubles import (
    CHUNK,
    FakeVoiceBackend,
    ManualActivationSource,
    PlaybackCompleted,
    RecordingAudioOutput,
    StreamingAudioInput,
    settle,
)
from harnessed import Agent, Service
from harnessed.kernel import Scope
from harnessed.testing import ScriptedModel, mount_plugin, reply
from pydantic import ValidationError

from cara.agent import Conversation, PromptActivation
from cara.audio import BufferedAudioInput, SwitchableOutput
from cara.automations import (
    AutomationStore,
    AutomationTools,
    BackgroundTasks,
    Scheduler,
)
from cara.conversations import ConversationStore
from cara.devices import LiveCameras
from cara.home.presence import PresenceTracker, room_sensors
from cara.settings import CaraSettings, load_settings
from cara.situation import (
    VOICE_ORIGIN,
    RoomRouting,
    RoomSettings,
    Situation,
    VoiceOrigin,
    Whereabouts,
)
from cara.voice import CollectVoiceInputs, ListenActivation
from cara.voice.backend import (
    BackendAudioEnd,
    BackendAudioFrame,
    TranscriptCompleted,
    TurnCompleted,
    TurnRef,
    TurnStarted,
)
from cara.voice.loop import VoiceRuntime

_HOUSE = """
audio:
  inputs: {local: null, kitchen_mic: 3}
  outputs:
    - {type: local, name: local}
    - {type: sonos, name: kitchen, ip_address: 192.0.2.42}
rooms:
  office: {name: Office, microphones: [local], speech_output: local}
  kitchen: {name: Kitchen, microphones: [kitchen_mic], speech_output: kitchen,
            music_output: kitchen, hue_room: Cuisine}
  hall: {name: Hall, speech_output: local}
"""


def test_missing_room_camera_never_redirects_video_to_another_room():
    office = RoomSettings(
        name="Office",
        cameras=("pi.overhead", "desktop.webcam"),
        default_camera="pi.overhead",
    )
    cameras = LiveCameras({"office": office})
    available = {"desktop.webcam"}

    assert cameras.preferred("office", available) == "pi.overhead"
    assert cameras.preferred("kitchen", available) is None


@pytest.fixture
def house(tmp_path):
    path = tmp_path / "cara.yml"
    path.write_text(_HOUSE, encoding="utf-8")
    return load_settings(path)


@pytest.mark.parametrize(
    ("before", "after", "problem"),
    [
        ("microphones: [local]", "microphones: [bad]", "unknown microphone"),
        (
            "microphones: [local]",
            "microphones: [kitchen_mic]",
            "assigned more than once",
        ),
        ("microphones: [local]", "microphones: []", "microphones without a room"),
        (", speech_output: kitchen", "", "needs speech_output"),
        ("music_output: kitchen", "music_output: missing", "unknown audio output"),
        (
            "microphones: [local]",
            "microphones: [{name: local, speech_output: missing}]",
            "unknown audio output",
        ),
    ],
)
def test_invalid_room_wiring_fails_on_load(tmp_path, before, after, problem):
    path = tmp_path / "cara.yml"
    path.write_text(_HOUSE.replace(before, after), encoding="utf-8")
    with pytest.raises(ValidationError, match=problem):
        load_settings(path)


async def test_microphone_owns_capture_reply_and_follow_up(house: CaraSettings):
    async with _voice_home(house) as home:
        home.activations.activate(ListenActivation(microphone="kitchen_mic"))
        home.activations.activate(ListenActivation(microphone="local"))
        await settle()
        (request,) = home.backend.start_requests
        assert request.room_id == "kitchen"
        (turn,) = home.backend.started_turns
        home.local_input.emit(CHUNK)
        await settle()
        assert home.backend.inputs == []
        home.kitchen_input.emit(CHUNK)
        await settle()
        assert home.backend.inputs == [(turn, 0)]
        home.backend.emit(TranscriptCompleted(turn))
        await settle()
        home.backend.emit_audio(BackendAudioFrame(turn, CHUNK))
        home.backend.emit_audio(BackendAudioEnd(turn))
        await settle()
        assert home.kitchen.chunks == [CHUNK]
        assert home.office.chunks == []
        home.backend.emit(TurnCompleted(turn))
        await settle()
        unavailable = asyncio.get_running_loop().create_future()
        missing = PromptActivation("Private reminder", "removed-room", unavailable)
        home.activations.activate(missing)
        assert await unavailable is False
        assert home.backend.assistant_prompts == []
        delivery = asyncio.get_running_loop().create_future()
        announcement = PromptActivation("Dinner is ready", "hall", delivery)
        home.activations.activate(announcement)
        await settle()
        announced = home.backend.started_turns[-1]
        home.backend.emit_audio(BackendAudioFrame(announced, CHUNK))
        home.backend.emit_audio(BackendAudioEnd(announced))
        assert await delivery
        assert home.office.chunks == [CHUNK]
        home.backend.emit(TurnCompleted(announced))
        await settle()
        home.activations.activate(ListenActivation(microphone="kitchen_mic"))
        await settle()
        assert home.outputs.selected.name == "kitchen"


_SHARED_ROOM = """
audio:
  inputs: {local: null, kitchen_mic: 3}
  outputs:
    - {type: local, name: local}
    - {type: sonos, name: kitchen, ip_address: 192.0.2.42}
rooms:
  office:
    name: Office
    speech_output: kitchen
    music_output: kitchen
    microphones: [{name: local, speech_output: local}, kitchen_mic]
"""


async def test_the_nearest_microphone_in_a_room_answers_through_its_own_speaker(
    tmp_path,
):
    path = tmp_path / "cara.yml"
    path.write_text(_SHARED_ROOM, encoding="utf-8")
    async with _voice_home(load_settings(path)) as home:
        farther = ListenActivation(microphone="kitchen_mic", nearest=False)
        home.activations.activate(farther)
        await settle()
        assert home.backend.start_requests == []

        home.activations.activate(ListenActivation(microphone="local"))
        await settle()
        assert home.outputs.selected.name == "local"
        assert home.backend.start_requests[0].room_id == "office"
        home.backend.emit(TurnCompleted(home.backend.started_turns[0]))
        await settle()

        home.activations.activate(ListenActivation(microphone="kitchen_mic"))
        await settle()
        assert home.outputs.selected.name == "kitchen"
        assert home.backend.start_requests[1].room_id == "office"


_SENSOR_HOUSE = """
audio:
  inputs: {local: null, kitchen_mic: 3}
  outputs:
    - {type: local, name: local}
    - {type: sonos, name: kitchen, ip_address: 192.0.2.42}
rooms:
  office: {name: Office, microphones: [local], speech_output: local,
           sensors: {presence: desk}}
  hall: {name: Hall, sensors: {motion: hall/pir}}
  kitchen: {name: Kitchen, microphones: [kitchen_mic], speech_output: kitchen,
            sensors: {presence: counter}}
"""


async def test_a_reply_follows_its_listener_into_the_next_room(tmp_path):
    path = tmp_path / "cara.yml"
    path.write_text(_SENSOR_HOUSE, encoding="utf-8")
    settings = load_settings(path)
    desk, hall_pir, counter = room_sensors(settings.rooms)

    whereabouts = Whereabouts()
    tracker = PresenceTracker(Situation(), whereabouts)
    async with _voice_home(settings) as home:
        whereabouts.subscribe(home.runtime.follow)
        tracker.sensor_changed(desk, active=True)
        home.activations.activate(ListenActivation(microphone="local"))
        await settle()
        (turn,) = home.backend.started_turns
        home.backend.emit(TranscriptCompleted(turn))
        asked_in_office = VoiceOrigin("office")
        tracker.heard(asked_in_office)
        home.backend.emit_audio(BackendAudioFrame(turn, CHUNK))
        await settle()
        assert home.office.chunks == [CHUNK]

        tracker.sensor_changed(desk, active=False)
        tracker.sensor_changed(hall_pir, active=True)
        await settle()
        assert (home.office.stop_calls, home.kitchen.chunks) == (0, [])
        tracker.sensor_changed(counter, active=True)
        await settle()
        assert home.office.stop_calls == 1
        assert home.kitchen.chunks == [CHUNK]
        home.backend.emit_audio(BackendAudioFrame(turn, CHUNK))
        home.backend.emit_audio(BackendAudioEnd(turn))
        await settle()
        assert (home.office.chunks, home.kitchen.chunks) == (
            [CHUNK],
            [CHUNK, CHUNK],
        )
        assert (
            PlaybackCompleted(turn, follow_up_room="kitchen") in home.backend.commands
        )

        home.backend.emit(TurnCompleted(turn))
        await settle()
        follow_up = TurnRef(UUID(int=1))
        home.backend.emit(TurnStarted(follow_up))
        await settle()
        home.local_input.emit(CHUNK)
        await settle()
        assert home.backend.inputs == []
        home.kitchen_input.emit(CHUNK)
        await settle()
        assert home.backend.inputs == [(follow_up, 0)]


async def test_reminders_keep_their_delivery_room_after_restart(tmp_path, house):
    path = tmp_path / "automations.sqlite3"
    store = AutomationStore(path)
    scheduler = Scheduler(store)
    speakers = [RecordingAudioOutput(option.name) for option in house.audio.outputs]
    outputs = SwitchableOutput(speakers, "local")
    routing = RoomRouting(
        house.rooms, default_output="local", select_output=outputs.select
    )
    tools = AutomationTools(routing)
    scheduler_service = Service(Scheduler, scheduler)
    tasks_service = Service(BackgroundTasks, scheduler.background_tasks)
    with _spoken_from(VoiceOrigin("kitchen")):
        async with (
            scheduler,
            mount_plugin(tools, services=[scheduler_service, tasks_service]) as plugin,
        ):
            await plugin.remind("Check oven", in_minutes=5)
            await plugin.remind("Get keys", in_minutes=6, room_id="hall")
    async with AutomationStore(path) as reopened:
        reminders = await reopened.automations(include_finished=False)
    assert [(a.instruction, a.room_id) for a in reminders] == [
        ("Check oven", "kitchen"),
        ("Get keys", "hall"),
    ]


async def test_dialogue_follows_the_user_and_the_source_room_tracks_the_microphone(
    tmp_path,
):
    model = ScriptedModel([reply("OK") for _ in range(3)])
    agent = Agent(model=model)
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    turns = [
        (VoiceOrigin("office"), "Plan my trip"),
        (VoiceOrigin("kitchen"), "Boil the kettle"),
        (VoiceOrigin("office"), "Continue my trip"),
    ]
    async with store, AsyncExitStack() as resources:
        conversation = Conversation(agent, store)
        resources.push_async_callback(conversation.close)
        for origin, prompt in turns:
            with _spoken_from(origin):
                answer = await conversation.start(prompt)
                async with aclosing(answer) as stream:
                    async for _ in stream:
                        pass
                await conversation.close()
    messages = [
        [message.text for message in request.messages] for request in model.requests
    ]
    assert "Source room of this interaction: kitchen" in messages[1]
    assert any("office] User: Plan my trip" in text for text in messages[1])
    assert "Source room of this interaction: office" in messages[2]
    assert any("Plan my trip" in text for text in messages[2])
    assert any("kitchen] User: Boil the kettle" in text for text in messages[2])


@contextmanager
def _spoken_from(origin: VoiceOrigin) -> Generator[None]:
    token = VOICE_ORIGIN.set(origin)
    try:
        yield
    finally:
        VOICE_ORIGIN.reset(token)


@dataclass(frozen=True, slots=True)
class _VoiceHome:
    runtime: VoiceRuntime
    backend: FakeVoiceBackend
    activations: ManualActivationSource
    outputs: SwitchableOutput
    office: RecordingAudioOutput
    kitchen: RecordingAudioOutput
    local_input: StreamingAudioInput
    kitchen_input: StreamingAudioInput


@asynccontextmanager
async def _voice_home(settings: CaraSettings) -> AsyncGenerator[_VoiceHome]:
    office, kitchen = [
        RecordingAudioOutput(output.name) for output in settings.audio.outputs
    ]
    outputs = SwitchableOutput([office, kitchen], "local")
    routing = RoomRouting(
        settings.rooms,
        default_output="local",
        select_output=outputs.select,
        move_output=outputs.move,
    )
    local_input, kitchen_input = StreamingAudioInput(), StreamingAudioInput()
    microphones = {
        "local": BufferedAudioInput(local_input),
        "kitchen_mic": BufferedAudioInput(kitchen_input),
    }
    activations = ManualActivationSource()
    backend = FakeVoiceBackend()
    async with asyncio.timeout(5), Scope() as scope, outputs:
        scope.on(
            CollectVoiceInputs, lambda event: event.activations.append(activations)
        )
        runtime = VoiceRuntime(
            backend=backend,
            audio_input=microphones,
            room_routing=routing,
            audio_output=outputs,
            scope=scope.plugin_scope,
            speech_prebuffer_seconds=0,
        )
        running = asyncio.create_task(runtime.run())
        await settle()
        try:
            yield _VoiceHome(
                runtime,
                backend,
                activations,
                outputs,
                office=office,
                kitchen=kitchen,
                local_input=local_input,
                kitchen_input=kitchen_input,
            )
        finally:
            await runtime.stop()
            await running
