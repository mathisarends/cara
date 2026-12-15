import asyncio
from datetime import datetime
from pathlib import Path

from doubles import ScriptedPrompts, cara_host
from harnessed.models import ModelRequest, UserMessage
from harnessed.testing import ScriptedModel, reply

from cara import run_channels
from cara.extensions.clock import Clock
from cara.situation import Situation, SituationalAwareness
from cara.threads import ThreadSettings, ThreadStore

ALWAYS_CONTINUE = ThreadSettings(idle_hours=None, day_starts_at=None)


def test_the_model_sees_each_situation_change_once_across_conversations(tmp_path):
    situation = Situation()
    situation.update("presence", "Der Nutzer ist in der Kueche.")
    situation.update("music", "Teardrop von Massive Attack laeuft.")
    first = ScriptedModel([reply("Hallo."), reply("Gut.")])
    _run(first, tmp_path, situation, "Hallo", "Wie geht's?")

    situation.update("music", "Die Musik ist pausiert.")
    returning = ScriptedModel([reply("Ruhig hier.")])
    _run(returning, tmp_path, situation, "Und jetzt?")

    opening = ["Der Nutzer ist in der Kueche.", "Teardrop von Massive Attack laeuft."]
    assert _reports(first.requests[0]) == opening
    assert _reports(first.requests[1]) == opening
    assert _reports(returning.requests[0]) == [*opening, "Die Musik ist pausiert."]
    # Reports join the history without a model request of their own.
    assert len(first.requests) == 2
    assert len(returning.requests) == 1


def test_the_model_knows_todays_date_from_its_first_step(tmp_path):
    situation = Situation()
    model = ScriptedModel([reply("Gestern war Donnerstag.")])
    clock = Clock(situation)

    # The clock reports first although it is mounted after the situation.
    _run(model, tmp_path, situation, "Welcher Tag war gestern?", clock=clock)

    today = (
        datetime.now().astimezone()
    )  # smelt: ignore[tests/nondeterministic-data] -- tests the clock adapter itself
    assert _reports(model.requests[0]) == [f"Today is {today:%A, %d %B %Y}."]


def _run(
    model: ScriptedModel,
    directory: Path,
    situation: Situation,
    *prompts: str,
    clock: Clock | None = None,
) -> None:
    thread_store = ThreadStore(directory / "threads.sqlite3")
    situational_awareness = SituationalAwareness(situation)
    scripted_prompts = ScriptedPrompts(*prompts)
    plugins = (
        [situational_awareness] if clock is None else [situational_awareness, clock]
    )
    host = cara_host(
        model,
        plugins=plugins,
        host_plugins=[scripted_prompts],
        thread_store=thread_store,
        thread_settings=ALWAYS_CONTINUE,
    )
    asyncio.run(run_channels(host))


def _reports(request: ModelRequest) -> list[str]:
    return [
        message.text.split(">", 1)[1].removesuffix("</situation>")
        for message in request.messages
        if isinstance(message, UserMessage) and message.text.startswith("<situation")
    ]
