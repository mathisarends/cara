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
from harnessed.testing import ScriptedModel, mount_plugin
from sonosify import SpeakerClient

from cara import LiveThread
from cara.audio import AudioFrame, BufferedAudioInput, SwitchableOutput
from cara.composition.devices import build_device_routing
from cara.composition.fast_path import command_plugins
from cara.extensions.hue import BeatSyncTools, HueBeatSync, HueCommands
from cara.extensions.sonos import SonosCommands, SonosSettings, SonosSpeaker
from cara.settings import CaraSettings, SettingsError, load_settings
from cara.situation import RoomSettings
from cara.speech import SPEECH_RECOGNITION, SPEECH_SYNTHESIS
from cara.voice import (
    ActivationKind,
    CollectCommands,
    CommandCatalog,
    CommandRule,
    SpokenConversation,
    VoiceCommand,
    spoken,
)


async def _catalog(
    scope: Scope, room_id: str | None, rules: tuple[CommandRule, ...]
) -> CommandCatalog:
    catalog = CommandCatalog()
    event = CollectCommands(room_id, catalog, rules)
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


@pytest.fixture
def hue_bridge(monkeypatch):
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
    return discovered, requests


def test_hue_scenes_are_bound_to_the_room_and_commands_only_write(hue_bridge):
    discovered, requests = hue_bridge
    settings = CaraSettings()

    async def run():
        rooms = {
            "office": RoomSettings(name="Arbeitszimmer", hue_room="Office"),
            "hall": RoomSettings(name="Flur", hue_room="Hall"),
        }
        hue = HueCommands(rooms)
        async with asyncio.timeout(3), Scope() as scope:
            await scope.install([hue], strict=True)
            await discovered.wait()
            catalog = await _catalog(scope, "office", settings.command_rules)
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


def test_yaml_can_replace_scene_grammar_and_pin_an_alias_to_another_room(
    tmp_path, hue_bridge
):
    discovered, requests = hue_bridge
    path = tmp_path / "cara.yml"
    path.write_text(
        """\
rooms:
  office: {name: Office, hue_room: Office, microphones: [local], speech_output: local}
  hall: {name: Hall, hue_room: Hall}
fast_path:
  use_defaults: false
  rules:
    mood:
      action: hue.scene
      phrases: ["Mood {scene}", "Set {scene} in the {room}"]
    welcome:
      action: hue.scene
      room: hall
      scene: Palm Beach
      phrases: [Welcome home]
    dark:
      action: hue.off
      phrases: ["Lights out in the {room}"]
""",
        encoding="utf-8",
    )
    settings = load_settings(path)

    async def run():
        hue = HueCommands(settings.rooms)
        async with asyncio.timeout(3), Scope() as scope:
            await scope.install([hue], strict=True)
            await discovered.wait()
            catalog = await _catalog(scope, "office", settings.command_rules)
            assert catalog.keyterms == ("Mood Palm Beach", "Mood Stadtregen")
            assert catalog.match("Szene Stadtregen") is None
            assert catalog.match("Szene Start Regen") is None
            assert catalog.match("Licht an") is None
            assert catalog.match("Mood Start Regen") is not None
            welcome = catalog.match("Welcome home")
            assert welcome is not None
            assert catalog.match("Set Palm Beach in the Hall") is welcome
            office_scene = catalog.match("Mood Palm Beach")
            assert office_scene is not None
            assert office_scene is not welcome
            off = catalog.match("Lights out in the Hall")
            assert off is not None
            await welcome.execute()
            await off.execute()
        assert requests[-2:] == [
            ("PUT", f"scene/{UUID(int=22)}"),
            ("PUT", f"grouped_light/{UUID(int=12)}"),
        ]

    asyncio.run(run())


def test_live_shortcuts_replace_extend_and_remove_defaults_between_turns(tmp_path):
    path = tmp_path / "cara.yml"
    audio = """\
audio:
  default: music
  outputs:
    - {type: sonos, name: music, ip_address: 192.0.2.2}
"""
    path.write_text(audio, encoding="utf-8")
    settings = load_settings(path)
    devices = build_device_routing(tmp_path, settings)
    shortcuts = """\
fast_path:
  rules:
    pause: {action: sonos.pause, phrases: [Hold the music]}
    skip: {action: sonos.next, phrases: [Skip this]}
    stop: null
"""

    async def edit(rules: str) -> None:
        async with devices.settings_file.edit():
            path.write_text(audio + rules, encoding="utf-8")

    async def run():
        commands = SonosCommands(devices.output, settings.rooms)
        async with asyncio.timeout(3), Scope() as scope:
            await scope.install([commands], strict=True)
            previous = await _catalog(scope, None, devices.command_rules())
            await edit(shortcuts)
            current = await _catalog(scope, None, devices.command_rules())
            assert previous.match("Pause") is not None
            assert previous.match("Hold the music") is None
            assert current.match("Pause") is None
            assert current.match("Hold the music") is not None
            assert current.match("Stopp") is None
            skip = current.match("Skip this")
            assert skip is not None
            assert current.match("Nächster Song") is skip
            invalid = shortcuts.replace("sonos.next", "sonos.typo")
            with pytest.raises(SettingsError, match=r"sonos\.typo"):
                await edit(invalid)
            restored = await _catalog(scope, None, devices.command_rules())
            assert restored.phrases == current.phrases
            await edit("fast_path: null\n")
            disabled = await _catalog(scope, None, devices.command_rules())
            assert disabled.phrases == ()

    asyncio.run(run())


def test_sonos_stop_only_releases_music_lights_started_here(tmp_path, monkeypatch):
    settings = CaraSettings.model_validate(
        {
            "hue_beatsync": {},
            "rooms": {
                "office": {
                    "name": "Office",
                    "microphones": ["local"],
                    "music_output": "local",
                    "speech_output": "local",
                    "hue_area": "Desk",
                }
            },
        }
    )
    assert settings.hue_beatsync is not None
    beat_sync = HueBeatSync(settings.hue_beatsync)
    requests = []
    current_area = "Desk"

    async def respond(transport, request):
        requests.append(request.url.path)
        if request.url.path == "/stop":
            return httpx2.Response(200, json={"running": False, "area": None})
        return httpx2.Response(200, json={"running": True, "area": current_area})

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)

    async def run():
        nonlocal current_area
        sonos_client = create_autospec(SpeakerClient, instance=True)
        speaker_settings = SonosSettings(name="local", ip_address="192.0.2.2")
        music = SonosSpeaker(speaker_settings, sonos_client)
        outputs = SwitchableOutput([music], "local")
        commands = list(
            command_plugins(tmp_path, settings, outputs, beat_sync=beat_sync)
        )
        tools = BeatSyncTools(beat_sync)
        async with asyncio.timeout(5), Scope() as scope, outputs:
            await scope.install(commands, strict=True)
            catalog = await _catalog(scope, "office", settings.command_rules)
            stop = catalog.match("Musik aus")
            assert stop is not None
            await stop.execute()
            assert requests == []
            async with mount_plugin(tools) as agent:
                await agent.start_hue_music_sync()
            await stop.execute()
            assert requests == ["/start", "/status", "/stop"]
            async with mount_plugin(tools) as agent:
                await agent.start_hue_music_sync()
            current_area = "Other room"
            await stop.execute()
            assert requests[3:] == ["/start", "/status"]
            assert sonos_client.stop.await_count == 3

    asyncio.run(run())


def test_music_uses_the_rooms_sonos_without_moving_speech():
    settings = CaraSettings()

    async def run():
        sonos_client = create_autospec(SpeakerClient, instance=True)
        sonos_client.get_volume.return_value = 57
        speaker_settings = SonosSettings(name="music", ip_address="192.0.2.2")
        music = SonosSpeaker(speaker_settings, sonos_client)
        speech = RecordingAudioOutput("desk")
        outputs = SwitchableOutput([speech, music], "desk")
        rooms = {
            "office": RoomSettings(name="Office", music_output="music"),
            "hall": RoomSettings(name="Hall"),
        }
        commands = SonosCommands(outputs, rooms)
        voice = SpokenConversation(1, command_rules=lambda: settings.command_rules)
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
            office = await _catalog(scope, "office", settings.command_rules)
            hall = await _catalog(scope, "hall", settings.command_rules)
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
