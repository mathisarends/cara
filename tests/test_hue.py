import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx
from doubles import ScriptedPrompts
from harnessed import SkillTools
from harnessed.kernel import Scope
from harnessed.models import ToolMessage
from harnessed.plugins import Filesystem, LocalWorkspace, Skills
from harnessed.testing import ScriptedModel, call, reply

from cara.agent import CaraAgent
from cara.hue import HueActivity
from cara.voice.lifecycle import UserTurnStarted, WakeWordDetected


def test_agent_edits_and_manual_edits_reach_the_next_event(tmp_path, monkeypatch):
    rules_path = tmp_path / ".cara" / "hue.yaml"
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
        activity = HueActivity(rules_path)
        wake = WakeWordDetected("hey_mycroft", 0.9, 1)
        listening = UserTurnStarted(uuid4())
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
                    call(Filesystem.write_file, path="hue.yaml", text=existing),
                    call(Filesystem.read_file, path="hue.yaml"),
                    call(Filesystem.edit, path="hue.yaml", old=existing, new=updated),
                    reply("Saved."),
                ]
            )
            prompts = ScriptedPrompts("Pulse the Office room on the wake word.")
            skill_directory = Path(__file__).resolve().parents[1] / "cara" / "skills"
            skills = Skills(skill_directory)
            workspace = LocalWorkspace(root=rules_path.parent)
            filesystem = Filesystem()
            agent = CaraAgent(
                model,
                plugins=[workspace, filesystem, skills],
                runtime_plugins=[prompts],
            )
            await agent.run()
            results = [
                m.text
                for m in model.requests[-1].messages
                if isinstance(m, ToolMessage)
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
