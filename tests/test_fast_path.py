import asyncio
import json
from unittest.mock import create_autospec
from uuid import UUID

import httpx2
import pytest
from doubles import (
    RecordingAudioOutput,
    StreamingAudioInput,
    TextSynthesizer,
    TextTranscriber,
)
from harnessed import Agent
from harnessed.kernel import Scope
from harnessed.testing import ScriptedModel
from sonosify import SonosClient

from cara import LiveThread
from cara.audio import AudioFrame, BufferedAudioInput, SwitchableOutput
from cara.extensions.hue import HueCommands
from cara.extensions.sonos import SonosCommands, SonosSettings, SonosSpeaker
from cara.situation import RoomSettings
from cara.speech import SPEECH_RECOGNITION, SPEECH_SYNTHESIS
from cara.voice import (
    ActivationKind,
    CollectCommands,
    CommandCatalog,
    SpokenConversation,
    VoiceCommand,
    spoken,
)


async def _catalog(scope: Scope, room_id: str) -> CommandCatalog:
    catalog = CommandCatalog()
    event = CollectCommands(room_id, catalog)
    await scope.dispatch(event)
    return catalog


def test_ambiguous_commands_are_never_resolved_by_plugin_order():
    async def execute() -> None:
        pytest.fail("Collecting and matching must have no side effects")

    commands = CommandCatalog()
    read = VoiceCommand("first scene", execute)
    other = VoiceCommand("other scene", execute)
    commands.add(("Szene Lesen", "Leselicht"), read)
    commands.add(("Szene   lesen!",), other)
    commands.add(("SZENE LESEN",), read)
    assert commands.match("Szene Lesen.") is None
    assert commands.phrases == ("leselicht",)
    assert commands.match("Leselicht?") is None
    assert commands.match("Kein Leselicht") is None
    assert commands.match("Leselicht und Musik") is None


def test_hue_scenes_are_bound_to_the_room_and_commands_only_write(monkeypatch):
    monkeypatch.setenv("HUE_BRIDGE_IP", "192.0.2.1")
    monkeypatch.setenv("HUE_APP_KEY", "a" * 32)
    rooms, scenes = [], []
    for number, name in enumerate(("Office", "Hall"), start=1):
        room_id = str(UUID(int=number))
        group = {"rid": str(UUID(int=number + 10)), "rtype": "grouped_light"}
        rooms.append(
            {
                "id": room_id,
                "metadata": {"name": name, "archetype": "office"},
                "services": [group],
            }
        )
        scenes.append(
            {
                "id": str(UUID(int=number + 20)),
                "metadata": {"name": "Palm Beach"},
                "group": {"rid": room_id, "rtype": "room"},
                "actions": [],
            }
        )
    scenes.append(
        {
            "id": str(UUID(int=31)),
            "metadata": {"name": "Stadtregen"},
            "group": {"rid": str(UUID(int=1)), "rtype": "room"},
            "actions": [],
        }
    )
    requests = []
    discovered = asyncio.Event()

    async def send(_client, request, **kwargs):
        path = request.url.path.removeprefix("/clip/v2/resource/")
        requests.append((request.method, path))
        if request.method == "GET":
            data = {"room": rooms, "scene": scenes}[path]
            if path == "scene":
                discovered.set()
        else:
            data = []
            assert json.loads(request.content) in (
                {"on": {"on": False}},
                {"recall": {"action": "active"}},
            )
        return httpx2.Response(200, json={"data": data}, request=request)

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)

    async def run():
        settings = {
            "office": RoomSettings(name="Arbeitszimmer", hue_room="Office"),
            "hall": RoomSettings(name="Flur", hue_room="Hall"),
        }
        hue = HueCommands(settings)
        async with asyncio.timeout(3), Scope() as scope:
            await scope.install([hue], strict=True)
            await discovered.wait()
            catalog = await _catalog(scope, "office")
            scene = catalog.match("Aktiviere die Szene Palm Beach!")
            hallway = catalog.match("Szene Palm Beach im Flur.")
            off = catalog.match("Mach bitte das Licht im Arbeitszimmer aus.")
            assert scene is not None
            assert hallway is not None
            assert off is not None
            assert catalog.match("Licht an aber nur im Flur") is None
            assert catalog.match("Szene unbekannt") is None
            assert catalog.keyterms == ("Szene Palm Beach", "Szene Stadtregen")
            rain = catalog.match("Szene Stadtregen")
            assert rain is not None
            assert catalog.match("Szene Start Regen.") is rain
            assert catalog.match("Szenestartregen,") is rain
            assert catalog.match("Szene Start Regen?") is None
            assert catalog.match("Szene Stadtregen nicht") is None
            await scene.execute()
            await hallway.execute()
            await off.execute()
        assert requests == [
            ("GET", "room"),
            ("GET", "scene"),
            ("PUT", f"scene/{UUID(int=21)}"),
            ("PUT", f"scene/{UUID(int=22)}"),
            ("PUT", f"grouped_light/{UUID(int=11)}"),
        ]

    asyncio.run(run())


def test_music_uses_the_rooms_sonos_without_moving_speech():
    async def run():
        sonos_client = create_autospec(SonosClient, instance=True)
        sonos_client.get_volume.return_value = 57
        settings = SonosSettings(name="music", ip_address="192.0.2.2")
        music = SonosSpeaker(settings, sonos_client)
        speech = RecordingAudioOutput("desk")
        outputs = SwitchableOutput([speech, music], "desk")
        rooms = {
            "office": RoomSettings(name="Office", music_output="music"),
            "hall": RoomSettings(name="Hall"),
        }
        commands = SonosCommands(outputs, rooms)
        voice = SpokenConversation(1)
        model = ScriptedModel([])
        agent = Agent(model=model)
        thread = LiveThread(agent)
        source = StreamingAudioInput()
        microphone = BufferedAudioInput(source)
        recognizer = TextTranscriber()
        synthesizer = TextSynthesizer()
        async with asyncio.timeout(3), Scope() as scope, outputs:
            scope.provide(LiveThread, thread)
            scope.provide(BufferedAudioInput, microphone)
            scope.provide(SPEECH_RECOGNITION, recognizer)
            scope.provide(SPEECH_SYNTHESIS, synthesizer)
            await scope.install([commands, voice], strict=True)
            backend = scope.get(spoken.VoiceBackend)
            assert backend is not None
            start = spoken.StartTurn(ActivationKind.WAKE_WORD, room_id="office")
            turn = (await backend.start_turn(start)).turn
            request = AudioFrame(0, b"Spotify pausieren.")
            await backend.send_input(turn, request)
            audio = backend.output_audio()
            assert await anext(audio) == spoken.BackendAudioEnd(turn)
            assert model.requests == []
            office = await _catalog(scope, "office")
            hall = await _catalog(scope, "hall")
            assert hall.match("Pause") is None
            louder = office.match("Lauter!")
            skip = office.match("Nächster Song")
            assert louder is not None
            assert skip is not None
            await louder.execute()
            await skip.execute()
            sonos_client.pause.assert_awaited_once()
            sonos_client.set_volume.assert_awaited_once_with(60)
            sonos_client.next.assert_awaited_once()
            assert outputs.selected.name == "desk"

    asyncio.run(run())
