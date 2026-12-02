import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from harnessed.kernel import Scope
from harnessed.testing import mount_plugin
from pydantic import ValidationError

from cara.hue import HueActivity, HueRules, HueSettingsTools
from cara.voice.lifecycle import UserTurnStarted, WakeWordDetected


def test_agent_edits_and_manual_edits_reach_the_next_event(tmp_path, monkeypatch):
    rules_path = tmp_path / ".cara" / "hue.yaml"
    hue_rules = HueRules(rules_path)
    room_id, group_id, lamp_id = (str(uuid4()) for _ in range(3))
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
        return httpx.Response(200, json=result, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setenv("HUE_BRIDGE_IP", "127.0.0.1")
    monkeypatch.setenv("HUE_APP_KEY", "offline-bridge-test-key")

    async def exercise():
        activity = HueActivity(hue_rules)
        settings = HueSettingsTools(hue_rules)
        wake = WakeWordDetected("hey_mycroft", 0.9, 1)
        listening = UserTurnStarted(uuid4())
        async with Scope() as scope, mount_plugin(settings) as tools:
            await scope.plugin(activity)
            await scope.dispatch(wake)
            assert await tools.list_hue_targets("room") == {room_id: "Office"}
            content = "wake_word: [{kind: room, target: Office, action: pulse}]"
            await tools.write_hue_rules(content)
            with pytest.raises(ValidationError):
                await tools.write_hue_rules(content.replace("pulse", "typo"))
            assert await tools.read_hue_rules() == content
            await scope.dispatch(wake)
            rules_path.write_text(
                f"listening: [{{kind: light, target: {lamp_id}, action: fade_on, brightness: 35}}]",
                encoding="utf-8",
            )
            await scope.dispatch(wake)
            await scope.dispatch(listening)
            rules_path.unlink()
            await scope.dispatch(listening)

    asyncio.run(exercise())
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
