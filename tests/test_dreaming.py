import asyncio
from datetime import datetime, time, timedelta
from pathlib import Path

from doubles import ScriptedPrompts, cara_host
from harnessed.models import ModelRequest, UserMessage
from harnessed.testing import ScriptedModel, call, reply

from cara import run_channels
from cara.extensions.memory import Dreamer, MemoryNotes
from cara.extensions.memory.dreaming import next_dream_at
from cara.threads import ThreadSettings, ThreadStore

ALWAYS_CONTINUE = ThreadSettings(idle_hours=None, day_starts_at=None)


def test_a_dream_changes_memory_with_the_memory_tool_and_cites_messages(tmp_path):
    (tmp_path / "USER.md").write_text(
        "# User\n- Wohnt in Bonn (said)\n", encoding="utf-8"
    )
    (tmp_path / "MEMORY.md").write_text(
        "- Trinkt Kaffee schwarz (said)\n", encoding="utf-8"
    )
    _talk(
        tmp_path,
        "Ich mag keinen Koriander.",
        "[Automation] Carry out this routine now: Wetter ansagen",
        "Ich bin letzte Woche nach Köln gezogen.",
        "Ich trinke gar keinen Kaffee mehr.",
    )
    consolidator = ScriptedModel(
        [
            _memory("add", "MEMORY.md", content="Mag keinen Koriander (said)"),
            _memory("patch", "USER.md", old_text="Bonn", content="Köln"),
            # The memory tool refuses an unmarked entry and skips a duplicate.
            _memory("add", "MEMORY.md", content="Mag Tee"),
            _memory("add", "MEMORY.md", content="mag keinen koriander (said)"),
            _memory("remove", "MEMORY.md", old_text="Kaffee"),
            call(
                "final_answer",
                changes=[
                    {"entry": "- Mag keinen Koriander (said)", "evidence": [1]},
                    {"entry": "Wohnt in Köln (said)", "evidence": [2]},
                    {"entry": "- Trinkt Kaffee schwarz (said)", "evidence": [3, 9]},
                ],
            ),
        ]
    )

    changes = _dream(consolidator, tmp_path)

    assert _user_messages(consolidator.requests[0]) == [
        "Ich mag keinen Koriander.",
        "Ich bin letzte Woche nach Köln gezogen.",
        "Ich trinke gar keinen Kaffee mehr.",
    ]
    assert [(change.entry, change.replaced) for change in changes] == [
        ("- Mag keinen Koriander (said)", None),
        ("- Wohnt in Köln (said)", "- Wohnt in Bonn (said)"),
        (None, "- Trinkt Kaffee schwarz (said)"),
    ]
    assert [len(change.evidence) for change in changes] == [1, 1, 1]
    assert (tmp_path / "USER.md").read_text(
        encoding="utf-8"
    ) == "# User\n- Wohnt in Köln (said)\n"
    assert (tmp_path / "MEMORY.md").read_text(
        encoding="utf-8"
    ) == "- Mag keinen Koriander (said)\n"
    diary = (tmp_path / "DREAMS.md").read_text(encoding="utf-8")
    assert "- Updated in USER.md: - Wohnt in Köln (said)" in diary
    assert "  - Before: - Wohnt in Bonn (said)" in diary
    assert "- Removed from MEMORY.md: - Trinkt Kaffee schwarz (said)" in diary
    assert '"Ich mag keinen Koriander."' in diary
    assert '"Ich trinke gar keinen Kaffee mehr."' in diary


def test_a_memory_file_edited_during_the_dream_keeps_the_edit(tmp_path):
    memory = tmp_path / "MEMORY.md"
    memory.write_text("- Trinkt Kaffee schwarz (said)\n", encoding="utf-8")
    _talk(tmp_path, "Ich mag keinen Koriander.")
    responses = [
        _memory("add", "MEMORY.md", content="Mag keinen Koriander (said)"),
        call("final_answer", changes=[]),
    ]
    consolidator = _EditsMemoryOnce(responses, memory)

    _dream(consolidator, tmp_path)

    assert memory.read_text(encoding="utf-8") == (
        "- Trinkt Tee (said)\n- Mag keinen Koriander (said)\n"
    )
    assert "- Added to MEMORY.md: - Mag keinen Koriander (said)" in (
        tmp_path / "DREAMS.md"
    ).read_text(encoding="utf-8")


def test_a_missed_night_is_dreamed_at_startup():
    now = datetime(2026, 12, 3, 10, 0).astimezone()
    dreamed_until = now - timedelta(days=1, hours=7)
    later_tonight = datetime(2026, 12, 4, 3, 0).astimezone()

    assert next_dream_at(time(3), dreamed_until, None, now) <= now
    assert next_dream_at(time(3), now - timedelta(hours=7), None, now) == later_tonight
    assert next_dream_at(time(3), None, None, now) == later_tonight
    failed_attempt = now - timedelta(hours=6, minutes=59)
    assert next_dream_at(time(3), dreamed_until, failed_attempt, now) == later_tonight


class _EditsMemoryOnce(ScriptedModel):
    """Edit the memory file the way Cara would while the dream thinks."""

    def __init__(self, responses, memory: Path) -> None:
        super().__init__(responses)
        self._memory = memory
        self._edited = False

    def stream(self, request):
        if not self._edited:
            self._memory.write_text("- Trinkt Tee (said)\n", encoding="utf-8")
            self._edited = True
        return super().stream(request)


def _memory(action: str, file: str, **arguments: str):
    return call("memory", action=action, file=file, **arguments)


def _talk(directory: Path, *prompts: str) -> None:
    replies = [reply("Okay.") for _ in prompts]
    model = ScriptedModel(replies)
    thread_store = ThreadStore(directory / "threads.sqlite3")
    scripted_prompts = ScriptedPrompts(*prompts)
    host = cara_host(
        model,
        host_plugins=[scripted_prompts],
        thread_store=thread_store,
        thread_settings=ALWAYS_CONTINUE,
    )
    asyncio.run(run_channels(host))


def _dream(model: ScriptedModel, directory: Path):
    async def dream():
        async with ThreadStore(directory / "threads.sqlite3") as thread_store:
            memory_notes = MemoryNotes(directory)
            dreamer = Dreamer(thread_store, model, memory_notes, directory)
            until = datetime.now().astimezone()  # smelt: ignore[tests/nondeterministic-data] -- the scheduler under test reads the wall clock.
            return await dreamer.dream(until - timedelta(hours=1), until)

    return asyncio.run(dream())


def _user_messages(request: ModelRequest) -> list[str]:
    (prompt,) = [m for m in request.messages if isinstance(m, UserMessage)]
    lines = prompt.text.split("</messages>")[0].splitlines()[1:]
    return [line.split(": ", 1)[1] for line in lines]
