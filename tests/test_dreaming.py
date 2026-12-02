import asyncio
from datetime import datetime, time, timedelta
from pathlib import Path

import pytest
from doubles import ScriptedPrompts
from harnessed.models import ModelRequest, UserMessage
from harnessed.testing import ScriptedModel, call, reply

from cara.agent import CaraAgent
from cara.extensions.memory import Dreamer, MemoryEditedError
from cara.extensions.memory.dreaming import next_dream_at
from cara.threads import ThreadSettings, ThreadStore

ALWAYS_CONTINUE = ThreadSettings(idle_hours=None, day_starts_at=None)


def test_a_dream_adds_and_updates_entries_the_user_backed(tmp_path):
    (tmp_path / "USER.md").write_text(
        "# User\n- Wohnt in Bonn (said)\n", encoding="utf-8"
    )
    _talk(
        tmp_path,
        "Ich mag keinen Koriander.",
        "[Automation] Carry out this routine now: Wetter ansagen",
        "Ich bin letzte Woche nach Köln gezogen.",
    )
    consolidator = ScriptedModel(
        [
            call(
                "final_answer",
                changes=[
                    _change("MEMORY.md", "- Mag keinen Koriander (said)", [1]),
                    _change("USER.md", "- Wohnt in Köln (said)", [2], replaces="U1"),
                    # Each of these breaks a rule, so the dream drops it.
                    _change(
                        "USER.md", "- Zieht gern um (inferred)", [2], replaces="U1"
                    ),
                    _change("MEMORY.md", "- Hat einen Hund (said)", [7]),
                    _change("MEMORY.md", "- mag keinen koriander (said)", [1]),
                    _change("MEMORY.md", "Mag Tee", [1]),
                ],
            )
        ]
    )

    changes = _dream(consolidator, tmp_path)

    assert _user_messages(consolidator.requests[0]) == [
        "Ich mag keinen Koriander.",
        "Ich bin letzte Woche nach Köln gezogen.",
    ]
    assert [change.entry for change in changes] == [
        "- Mag keinen Koriander (said)",
        "- Wohnt in Köln (said)",
    ]
    assert (tmp_path / "USER.md").read_text(
        encoding="utf-8"
    ) == "# User\n- Wohnt in Köln (said)\n"
    assert (tmp_path / "MEMORY.md").read_text(
        encoding="utf-8"
    ) == "- Mag keinen Koriander (said)\n"
    diary = (tmp_path / "DREAMS.md").read_text(encoding="utf-8")
    assert "- Updated in USER.md: - Wohnt in Köln (said)" in diary
    assert "  - Before: - Wohnt in Bonn (said)" in diary
    assert '"Ich mag keinen Koriander."' in diary


def test_a_memory_file_edited_during_the_dream_is_left_alone(tmp_path):
    memory = tmp_path / "MEMORY.md"
    memory.write_text("- Trinkt Kaffee schwarz (said)\n", encoding="utf-8")
    _talk(tmp_path, "Ich mag keinen Koriander.")
    answer = call(
        "final_answer",
        changes=[_change("MEMORY.md", "- Mag keinen Koriander (said)", [1])],
    )
    consolidator = _EditsMemoryWhileAnswering([answer], memory)

    with pytest.raises(MemoryEditedError):
        _dream(consolidator, tmp_path)

    assert memory.read_text(encoding="utf-8") == "- Trinkt Tee (said)\n"
    assert not (tmp_path / "DREAMS.md").exists()


def test_a_missed_night_is_dreamed_at_startup():
    now = datetime(2026, 12, 3, 10, 0).astimezone()
    dreamed_until = now - timedelta(days=1, hours=7)
    later_tonight = datetime(2026, 12, 4, 3, 0).astimezone()

    assert next_dream_at(time(3), dreamed_until, None, now) <= now
    assert next_dream_at(time(3), now - timedelta(hours=7), None, now) == later_tonight
    assert next_dream_at(time(3), None, None, now) == later_tonight
    failed_attempt = now - timedelta(hours=6, minutes=59)
    assert next_dream_at(time(3), dreamed_until, failed_attempt, now) == later_tonight


class _EditsMemoryWhileAnswering(ScriptedModel):
    def __init__(self, responses, memory: Path) -> None:
        super().__init__(responses)
        self._memory = memory

    def stream(self, request):
        self._memory.write_text("- Trinkt Tee (said)\n", encoding="utf-8")
        return super().stream(request)


def _change(file: str, entry: str, evidence: list[int], replaces: str | None = None):
    return {"file": file, "entry": entry, "evidence": evidence, "replaces": replaces}


def _talk(directory: Path, *prompts: str) -> None:
    replies = [reply("Okay.") for _ in prompts]
    model = ScriptedModel(replies)
    thread_store = ThreadStore(directory / "threads.sqlite3")
    scripted_prompts = ScriptedPrompts(*prompts)
    agent = CaraAgent(
        model,
        runtime_plugins=[scripted_prompts],
        thread_store=thread_store,
        thread_settings=ALWAYS_CONTINUE,
    )
    asyncio.run(agent.run())


def _dream(model: ScriptedModel, directory: Path):
    async def dream():
        async with ThreadStore(directory / "threads.sqlite3") as thread_store:
            dreamer = Dreamer(thread_store, model, directory)
            until = datetime.now().astimezone()  # smelt: ignore[tests/nondeterministic-data] -- the scheduler under test reads the wall clock.
            return await dreamer.dream(until - timedelta(hours=1), until)

    return asyncio.run(dream())


def _user_messages(request: ModelRequest) -> list[str]:
    (prompt,) = [m for m in request.messages if isinstance(m, UserMessage)]
    lines = prompt.text.split("</messages>")[0].splitlines()[1:]
    return [line.split(": ", 1)[1] for line in lines]
