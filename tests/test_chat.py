import asyncio
from datetime import timedelta

from harnessed import Plugin, tool
from harnessed.models import ToolMessage, UserMessage
from harnessed.testing import ScriptedModel, call, reply

from cara import CaraAgent
from cara.extensions.chat import ChatTerminal, EffectGate, EffectPolicy, TextChat
from cara.threads import ThreadStore


class Speaker(Plugin):
    def __init__(self, volumes: list[int]) -> None:
        super().__init__()
        self._volumes = volumes

    @tool
    def set_volume(self, volume: int) -> str:
        """Set the speaker volume."""
        self._volumes.append(volume)
        return "done"


def test_a_scripted_chat_holds_back_home_effects_and_starts_new_threads(
    tmp_path, capsys
):
    volumes: list[int] = []
    model = ScriptedModel(
        [
            call(Speaker.set_volume, volume=30),
            reply("Ich hätte ihn auf dreißig gestellt."),
            reply("Gern."),
        ]
    )
    terminal = ChatTerminal(("Mach lauter.", "/new", "Danke."), interactive=False)
    thread_store = ThreadStore(tmp_path / "threads.sqlite3")
    speaker = Speaker(volumes)
    effect_gate = EffectGate([Speaker.set_volume], EffectPolicy.DENY, terminal)
    text_chat = TextChat(
        terminal,
        thread_store,
        request_path=tmp_path / "last-request.md",
        wait=timedelta(0),
    )
    agent = CaraAgent(
        model,
        plugins=[speaker, effect_gate],
        runtime_plugins=[text_chat],
        thread_store=thread_store,
    )

    asyncio.run(asyncio.wait_for(agent.run(), 10))

    assert volumes == []
    (denied,) = [m for m in model.requests[1].messages if isinstance(m, ToolMessage)]
    assert "switched off" in denied.text
    last_turn = [
        m.text for m in model.requests[2].messages if isinstance(m, UserMessage)
    ]
    assert last_turn == ["Danke."]
    assert "Ich hätte ihn auf dreißig gestellt." in capsys.readouterr().out
