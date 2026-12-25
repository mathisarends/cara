import asyncio
from contextlib import aclosing
from uuid import UUID

import pytest
from doubles import (
    CHUNK,
    FakeVoiceBackend,
    ManualActivationSource,
    RecordingAudioOutput,
    StreamingAudioInput,
    settle,
)
from harnessed import Agent, Service
from harnessed.kernel import Scope
from harnessed.testing import ScriptedModel, mount_plugin, reply
from pydantic import ValidationError

from cara.agent import LiveThread, PromptActivation
from cara.audio import BufferedAudioInput, SwitchableOutput
from cara.extensions.automations import (
    AutomationStore,
    AutomationTools,
    BackgroundTasks,
    Scheduler,
)
from cara.extensions.presence import PresenceTracker, room_sensors
from cara.settings import CaraSettings, load_settings
from cara.situation import (
    VOICE_ORIGIN,
    RoomRouting,
    Situation,
    VoiceOrigin,
    Whereabouts,
)
from cara.threads import ThreadStore
from cara.voice import CollectVoiceInputs, ListenActivation
from cara.voice.runtime import VoiceRuntime
from cara.voice.spoken import (
    BackendAudioEnd,
    BackendAudioFrame,
    TranscriptCompleted,
    TurnCompleted,
    TurnRef,
    TurnStarted,
)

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
    ],
)
def test_invalid_room_wiring_fails_on_load(tmp_path, before, after, problem):
    path = tmp_path / "cara.yml"
    path.write_text(_HOUSE.replace(before, after), encoding="utf-8")
    with pytest.raises(ValidationError, match=problem):
        load_settings(path)


def test_microphone_owns_capture_reply_and_follow_up(house: CaraSettings):
    async def scenario():
        office, kitchen = [
            RecordingAudioOutput(output.name) for output in house.audio.outputs
        ]
        outputs = SwitchableOutput([office, kitchen], "local")
        routing = RoomRouting(
            house.rooms, default_output="local", select_output=outputs.select
        )
        local_input, kitchen_input = StreamingAudioInput(), StreamingAudioInput()
        microphones = {
            "local": BufferedAudioInput(local_input),
            "kitchen_mic": BufferedAudioInput(kitchen_input),
        }
        activations = ManualActivationSource()
        backend = FakeVoiceBackend()
        async with Scope() as scope, outputs:
            scope.on(
                CollectVoiceInputs, lambda event: event.activations.append(activations)
            )
            runtime = VoiceRuntime(
                backend=backend,
                audio_input=microphones,
                room_routing=routing,
                audio_output=outputs,
                scope=scope.plugin_scope,
            )
            task = asyncio.create_task(runtime.run())
            try:
                await settle()
                activations.activate(ListenActivation(microphone="kitchen_mic"))
                activations.activate(ListenActivation(microphone="local"))
                await settle()
                (request,) = backend.start_requests
                assert request.room_id == "kitchen"
                (turn,) = backend.started_turns
                local_input.emit(CHUNK)
                await settle()
                assert backend.inputs == []
                kitchen_input.emit(CHUNK)
                await settle()
                assert backend.inputs == [(turn, 0)]
                backend.emit(TranscriptCompleted(turn))
                await settle()
                backend.emit_audio(BackendAudioFrame(turn, CHUNK))
                backend.emit_audio(BackendAudioEnd(turn))
                await settle()
                assert kitchen.chunks == [CHUNK]
                assert office.chunks == []
                backend.emit(TurnCompleted(turn))
                await settle()
                unavailable = asyncio.get_running_loop().create_future()
                missing = PromptActivation(
                    "Private reminder", "removed-room", unavailable
                )
                activations.activate(missing)
                assert await unavailable is False
                assert backend.assistant_prompts == []
                delivery = asyncio.get_running_loop().create_future()
                announcement = PromptActivation("Dinner is ready", "hall", delivery)
                activations.activate(announcement)
                await settle()
                announced = backend.started_turns[-1]
                backend.emit_audio(BackendAudioFrame(announced, CHUNK))
                backend.emit_audio(BackendAudioEnd(announced))
                assert await delivery
                assert office.chunks == [CHUNK]
                backend.emit(TurnCompleted(announced))
                await settle()
                activations.activate(ListenActivation(microphone="kitchen_mic"))
                await settle()
                assert outputs.selected.name == "kitchen"
            finally:
                await runtime.stop()
                await task

    async def run():
        async with asyncio.timeout(5):
            await scenario()

    asyncio.run(run())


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


def test_a_reply_follows_its_listener_into_the_next_room(tmp_path):
    path = tmp_path / "cara.yml"
    path.write_text(_SENSOR_HOUSE, encoding="utf-8")
    settings = load_settings(path)
    desk, hall_pir, counter = room_sensors(settings.rooms)

    async def scenario():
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
        whereabouts = Whereabouts()
        situation = Situation()
        tracker = PresenceTracker(situation, whereabouts)
        local_input, kitchen_input = StreamingAudioInput(), StreamingAudioInput()
        microphones = {
            "local": BufferedAudioInput(local_input),
            "kitchen_mic": BufferedAudioInput(kitchen_input),
        }
        activations = ManualActivationSource()
        backend = FakeVoiceBackend()
        async with Scope() as scope, outputs:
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
            whereabouts.subscribe(runtime.follow)
            task = asyncio.create_task(runtime.run())
            try:
                await settle()
                tracker.sensor_changed(desk, True)
                activations.activate(ListenActivation(microphone="local"))
                await settle()
                (turn,) = backend.started_turns
                backend.emit(TranscriptCompleted(turn))
                asked_in_office = VoiceOrigin("office")
                tracker.heard(asked_in_office)
                backend.emit_audio(BackendAudioFrame(turn, CHUNK))
                await settle()
                assert office.chunks == [CHUNK]

                tracker.sensor_changed(desk, False)
                tracker.sensor_changed(hall_pir, True)
                await settle()
                assert (office.stop_calls, kitchen.chunks) == (0, [])
                tracker.sensor_changed(counter, True)
                await settle()
                assert office.stop_calls == 1
                assert kitchen.chunks == [CHUNK]
                backend.emit_audio(BackendAudioFrame(turn, CHUNK))
                backend.emit_audio(BackendAudioEnd(turn))
                await settle()
                assert (office.chunks, kitchen.chunks) == ([CHUNK], [CHUNK, CHUNK])

                backend.emit(TurnCompleted(turn))
                await settle()
                follow_up = TurnRef(UUID(int=1))
                backend.emit(TurnStarted(follow_up))
                await settle()
                local_input.emit(CHUNK)
                await settle()
                assert backend.inputs == []
                kitchen_input.emit(CHUNK)
                await settle()
                assert backend.inputs == [(follow_up, 0)]
            finally:
                await runtime.stop()
                await task

    async def run():
        async with asyncio.timeout(5):
            await scenario()

    asyncio.run(run())


def test_reminders_keep_their_delivery_room_after_restart(tmp_path, house):
    async def run():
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
        origin = VoiceOrigin("kitchen")
        token = VOICE_ORIGIN.set(origin)
        try:
            async with (
                scheduler,
                mount_plugin(
                    tools, services=[scheduler_service, tasks_service]
                ) as plugin,
            ):
                await plugin.remind("Check oven", in_minutes=5)
                await plugin.remind("Get keys", in_minutes=6, room_id="hall")
        finally:
            VOICE_ORIGIN.reset(token)
        async with AutomationStore(path) as reopened:
            reminders = await reopened.automations(include_finished=False)
        assert [(a.instruction, a.room_id) for a in reminders] == [
            ("Check oven", "kitchen"),
            ("Get keys", "hall"),
        ]

    asyncio.run(run())


def test_room_change_continues_a_recognized_speaker_and_separates_unknown_voices(
    tmp_path,
):
    async def run():
        model = ScriptedModel([reply("OK") for _ in range(5)])
        agent = Agent(model=model)
        store = ThreadStore(tmp_path / "threads.sqlite3")
        turns = [
            (VoiceOrigin("office", "Anna"), "Plan my trip"),
            (VoiceOrigin("kitchen"), "Boil the kettle"),
            (VoiceOrigin("office"), "Turn the lights on"),
            (VoiceOrigin("kitchen", "Anna"), "Continue my trip"),
            (VoiceOrigin("kitchen"), "Is it ready?"),
        ]
        async with store:
            live_thread = LiveThread(agent, store)
            try:
                for origin, prompt in turns:
                    token = VOICE_ORIGIN.set(origin)
                    try:
                        answer = await live_thread.start(prompt)
                        async with aclosing(answer) as stream:
                            async for _ in stream:
                                pass
                    finally:
                        VOICE_ORIGIN.reset(token)
            finally:
                await live_thread.close()
        messages = [
            [message.text for message in request.messages] for request in model.requests
        ]
        assert "Source room of this interaction: kitchen" in messages[3]
        assert "Plan my trip" in messages[3]
        assert "Boil the kettle" not in messages[3]
        assert "Boil the kettle" in messages[4]
        assert "Turn the lights on" not in messages[4]
        assert "Plan my trip" not in messages[4]

    asyncio.run(run())
