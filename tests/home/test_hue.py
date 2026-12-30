import json
from pathlib import Path
from uuid import UUID

import httpx2
import pytest
import yaml
from doubles import ScriptedPrompts, cara_host
from harnessed import SkillTools
from harnessed.kernel import Scope
from harnessed.models import ToolMessage
from harnessed.plugins import FileTools, LocalWorkspace, Skills
from harnessed.testing import ScriptedModel, call, reply

from cara import run_channels
from cara.home.hue import HueActivity
from cara.voice.lifecycle import (
    ListeningTimeoutWarning,
    UserSpeechStarted,
    UserTurnStarted,
    VoiceConversationEnded,
    WakeWordDetected,
)

_ROOM_ID = "00000000-0000-4000-8000-000000000010"
_SCENE_ID = "00000000-0000-4000-8000-000000000011"
_DESK_ID = "00000000-0000-4000-8000-000000000012"
_DESK_SCENE_WRITE = (
    f"light/{_DESK_ID}",
    {"on": {"on": True}, "dimming": {"brightness": 27}},
)


async def test_agent_edits_and_manual_edits_reach_the_next_event(
    tmp_path, monkeypatch, example_skills
):
    rules_path = tmp_path / ".cara" / "hue.yaml"
    room_id, group_id, lamp_id = (str(UUID(int=number)) for number in range(1, 4))
    room = {
        "id": room_id,
        "metadata": {"name": "Office", "archetype": "office"},
        "services": [{"rid": group_id, "rtype": "grouped_light"}],
    }
    writes = []

    async def send(_client, request, **kwargs):
        path = request.url.path.removeprefix("/clip/v2/resource/")
        if request.method == "GET":
            assert path in {"room", f"room/{room_id}"}
            result = {"data": [room]}
        else:
            assert request.method == "PUT"
            writes.append((path, json.loads(request.content)))
            result = {"data": []}
        return httpx2.Response(200, json=result, request=request)

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    monkeypatch.setenv("HUE_BRIDGE_IP", "127.0.0.1")
    monkeypatch.setenv("HUE_APP_KEY", "offline-bridge-test-key")

    activity = HueActivity(rules_path)
    wake = WakeWordDetected("hey_mycroft", 0.9, 1)
    listening = UserTurnStarted(UUID(int=10))
    async with Scope() as scope:
        await scope.plugin(activity)
        await scope.dispatch(wake)
        existing = "idle: []\n"
        updated = (
            existing + "wake_word: [{kind: room, target: Office, action: pulse}]\n"
        )
        model = ScriptedModel(
            [
                call(SkillTools.load_skill, name="hue-activity"),
                call(FileTools.write_file, path="hue.yaml", text=existing),
                call(FileTools.read_file, path="hue.yaml"),
                call(FileTools.edit, path="hue.yaml", old=existing, new=updated),
                reply("Saved."),
            ]
        )
        prompts = ScriptedPrompts("Pulse the Office room on the wake word.")
        hue_skills = Skills(example_skills)
        workspace = LocalWorkspace(root=rules_path.parent)
        filesystem = FileTools()
        host = cara_host(
            model,
            plugins=[workspace, filesystem, hue_skills],
            host_plugins=[prompts],
        )
        await run_channels(host)
        results = [
            m.text for m in model.requests[-1].messages if isinstance(m, ToolMessage)
        ]
        assert "fade_off" in results[0]
        assert results[2] == existing
        assert rules_path.read_text(encoding="utf-8") == updated
        await scope.dispatch(wake)
        rules_path.write_text(
            f"listening: [{{kind: light, target: {lamp_id}, action: fade_on, brightness: 35}}]",
            encoding="utf-8",
        )
        await scope.dispatch(wake)
        await scope.dispatch(listening)
        rules_path.unlink()
        await scope.dispatch(listening)
    assert writes == [
        (f"grouped_light/{group_id}", {"alert": {"action": "breathe"}}),
        (
            f"light/{lamp_id}",
            {
                "on": {"on": True},
                "dimming": {"brightness": 35},
                "dynamics": {"duration": 300},
            },
        ),
    ]


async def test_timeout_dims_the_indicator_until_speech_or_idle(tmp_path, monkeypatch):
    brightness = []

    async def send(_client, request, **kwargs):
        body = json.loads(request.content)
        brightness.append(body["dimming"]["brightness"] if body["on"]["on"] else 0)
        return httpx2.Response(200, json={"data": []}, request=request)

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    monkeypatch.setenv("HUE_BRIDGE_IP", "127.0.0.1")
    monkeypatch.setenv("HUE_APP_KEY", "offline-bridge-test-key")
    rules = tmp_path / "hue.yaml"
    example = Path(__file__).parents[2] / "examples" / "hue-conversation-light.yaml"
    rules.write_text(
        example.read_text(encoding="utf-8").replace("Cara Status", _DESK_ID),
        encoding="utf-8",
    )
    async with Scope() as scope:
        activity = HueActivity(rules)
        await scope.plugin(activity)
        first = UUID(int=1)
        await scope.dispatch(UserTurnStarted(first))
        await scope.dispatch(ListeningTimeoutWarning(first, 8))
        await scope.dispatch(UserSpeechStarted(first))
        second = UUID(int=2)
        await scope.dispatch(UserTurnStarted(second))
        await scope.dispatch(ListeningTimeoutWarning(second, 8))
        await scope.dispatch(VoiceConversationEnded("inactivity"))

    assert brightness == [25, 5, 25, 25, 5, 0]


async def _room_action_writes(tmp_path, monkeypatch, rule):
    lights = [
        {
            "id": light_id,
            "owner": {"rtype": "device", "rid": device_id},
            "metadata": {"name": name},
            "on": {"on": True},
        }
        for name, light_id, device_id in (
            ("Desk", _DESK_ID, str(UUID(int=11))),
            ("Shelf", str(UUID(int=12)), str(UUID(int=13))),
            ("Hall", str(UUID(int=16)), str(UUID(int=17))),
        )
    ]
    room = {
        "id": _ROOM_ID,
        "metadata": {"name": "Office", "archetype": "office"},
        "children": [light["owner"] for light in lights[:2]],
    }
    desk_state = {"on": {"on": True}, "dimming": {"brightness": 27}}
    scene = {
        "id": _SCENE_ID,
        "metadata": {"name": "Focus"},
        "group": {"rtype": "room", "rid": _ROOM_ID},
        "actions": [
            {
                "target": {"rtype": "light", "rid": lights[0]["id"]},
                "action": desk_state,
            },
            {
                "target": {"rtype": "light", "rid": lights[1]["id"]},
                "action": {"on": {"on": False}},
            },
        ],
    }
    other_scene = {
        **scene,
        "id": str(UUID(int=14)),
        "group": {"rtype": "room", "rid": str(UUID(int=15))},
    }
    inventory = {
        f"room/{_ROOM_ID}": [room],
        "scene": [other_scene, scene],
        "light": lights,
    }
    writes = []

    async def send(_client, request, **kwargs):
        path = request.url.path.removeprefix("/clip/v2/resource/")
        if request.method == "PUT":
            writes.append((path, json.loads(request.content)))
            data = []
        else:
            data = inventory[path]
        return httpx2.Response(200, json={"data": data}, request=request)

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    monkeypatch.setenv("HUE_BRIDGE_IP", "127.0.0.1")
    monkeypatch.setenv("HUE_APP_KEY", "offline-bridge-test-key")
    rules_path = tmp_path / "hue.yaml"
    content = yaml.safe_dump(
        {"wake_word": [{"kind": "room", "target": _ROOM_ID, **rule}]}
    )
    rules_path.write_text(content, encoding="utf-8")

    activity = HueActivity(rules_path)
    wake = WakeWordDetected("hey_mycroft", 0.9, 1)
    async with Scope() as scope:
        await scope.plugin(activity)
        await scope.dispatch(wake)
    return writes


@pytest.mark.parametrize(
    ("rule", "expected_writes"),
    [
        (
            {"action": "scene", "scene": "Focus"},
            [(f"scene/{_SCENE_ID}", {"recall": {"action": "active"}})],
        ),
        (
            {"action": "scene", "scene": "Focus", "lights": ["Desk"]},
            [_DESK_SCENE_WRITE],
        ),
        (
            {
                "target": {"label": "Former office", "id": _ROOM_ID},
                "action": "scene",
                "scene": {"label": "Former scene", "id": _SCENE_ID},
                "lights": [{"label": "Shelf", "id": _DESK_ID}],
            },
            [_DESK_SCENE_WRITE],
        ),
        (
            {
                "action": "scene",
                "scene": "Focus",
                "lights": [
                    {"label": "Desk", "id": "00000000-0000-4000-8000-000000000099"}
                ],
            },
            [],
        ),
        ({"action": "scene", "scene": "Focus", "lights": []}, []),
        (
            {"action": "scene", "scene": "Focus", "lights": ["Desk", "Hall"]},
            [],
        ),
    ],
    ids=[
        "scene for the whole room",
        "scene for one light",
        "resolve labelled resources by their id",
        "ignore a light the room no longer has",
        "leave an empty selection alone",
        "ignore a light of another room",
    ],
)
async def test_room_actions_respect_the_light_selection(
    tmp_path, monkeypatch, rule, expected_writes
):
    assert await _room_action_writes(tmp_path, monkeypatch, rule) == expected_writes


async def test_fade_on_sends_color_to_the_selected_light(tmp_path, monkeypatch):
    rule = {"action": "fade_on", "color": "#ffc080", "lights": ["Desk"]}
    [(path, payload)] = await _room_action_writes(tmp_path, monkeypatch, rule)
    assert path == f"light/{_DESK_ID}"
    assert "xy" in payload["color"]
