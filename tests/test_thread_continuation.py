import asyncio
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from doubles import is_conversation_notice
from harnessed import Agent
from harnessed.kernel import Scope
from harnessed.models import (
    AssistantMessage,
    Model,
    ModelChunk,
    ModelRequest,
    UserMessage,
)
from harnessed.testing import CallbackModel, ScriptedModel, reply

from cara import LiveThread
from cara.extensions.thread_continuation import ThreadContinuationJudge
from cara.threads import (
    THREAD_CONTINUATION,
    MessageRole,
    StoredMessage,
    ThreadSettings,
    ThreadStore,
)

_ALWAYS_CONTINUE = ThreadSettings(idle_hours=None, day_starts_at=None)
_ALWAYS_NEW = ThreadSettings(idle_hours=1e-9, day_starts_at=None)
_SAID_AT = datetime(2026, 12, 5, 18, 0).astimezone()
_RECENT = (
    StoredMessage("thread", MessageRole.USER, "Wie wird das Wetter?", _SAID_AT),
    StoredMessage("thread", MessageRole.ASSISTANT, "Sonnig, 12 Grad.", _SAID_AT),
)


class _Continuation:
    """Answers whether the thread goes on as told, noting what it was asked."""

    def __init__(self, *, continues: bool) -> None:
        self._continues = continues
        self.asked: list[tuple[str, list[str]]] = []

    async def __call__(
        self, prompt: str, recent: Sequence[StoredMessage], pause: timedelta
    ) -> bool:
        self.asked.append((prompt, [message.text for message in recent]))
        return self._continues


@pytest.mark.parametrize(
    ("continues", "dialogue"),
    [
        (
            True,
            ["Heute Abend gibt es Lasagne.", "Notiert: Lasagne.", "Wie wird das Wetter?"],
        ),
        (False, ["Wie wird das Wetter?"]),
    ],
)
def test_the_continuation_check_decides_whether_the_next_prompt_opens_a_new_thread(
    tmp_path: Path, continues: bool, dialogue: list[str]
) -> None:
    continuation = _Continuation(continues=continues)
    model = ScriptedModel([reply("Notiert: Lasagne."), reply("Sonnig.")])

    asyncio.run(
        _conversations(
            model,
            tmp_path,
            _ALWAYS_CONTINUE,
            continuation,
            "Heute Abend gibt es Lasagne.",
            "Wie wird das Wetter?",
        )
    )

    # The first prompt has no thread with messages to continue.
    assert continuation.asked == [
        (
            "Wie wird das Wetter?",
            ["Heute Abend gibt es Lasagne.", "Notiert: Lasagne."],
        )
    ]
    assert _dialogue(model.requests[1]) == dialogue


def test_a_thread_over_by_the_time_limits_starts_without_asking(tmp_path: Path) -> None:
    continuation = _Continuation(continues=True)
    model = ScriptedModel([reply("Notiert: Lasagne."), reply("Sonnig.")])

    asyncio.run(
        _conversations(
            model,
            tmp_path,
            _ALWAYS_NEW,
            continuation,
            "Heute Abend gibt es Lasagne.",
            "Wie wird das Wetter?",
        )
    )

    assert continuation.asked == []
    assert _dialogue(model.requests[1]) == ["Wie wird das Wetter?"]


@pytest.mark.parametrize(
    ("written", "continues"),
    [
        ("new", False),
        ("New, since the user asks about music now.", False),
        ("continue", True),
        # Unsure answers keep the context of a possible follow-up.
        ("maybe", True),
    ],
)
def test_the_judge_starts_a_new_thread_only_when_the_model_says_so(
    written: str, continues: bool
) -> None:
    seen: list[str] = []

    async def write(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
        seen.append(request.messages[-1].text)
        yield ModelChunk(text=written)

    judged = asyncio.run(
        _judged(CallbackModel(write), "Spiel was Ruhiges.", timedelta(minutes=30))
    )

    assert judged is continues
    (shown,) = seen
    assert "User: Wie wird das Wetter?\nCara: Sonnig, 12 Grad." in shown
    assert shown.endswith("What the user says now: Spiel was Ruhiges.")


def test_the_judge_keeps_the_thread_after_a_short_pause_or_a_failure() -> None:
    async def fail(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
        raise ConnectionError("offline")
        yield ModelChunk(text="new")

    failing_model = CallbackModel(fail)

    short_pause = asyncio.run(
        _judged(failing_model, "Spiel was Ruhiges.", timedelta(seconds=30))
    )
    failed = asyncio.run(
        _judged(failing_model, "Spiel was Ruhiges.", timedelta(minutes=30))
    )

    assert short_pause is True
    assert failed is True


async def _judged(model: Model, prompt: str, pause: timedelta) -> bool:
    judge = ThreadContinuationJudge(model, ask_after=timedelta(minutes=2))
    async with asyncio.timeout(5), Scope() as scope:
        await scope.install([judge], strict=True)
        return await scope.get(THREAD_CONTINUATION)(prompt, _RECENT, pause)


async def _conversations(
    model: ScriptedModel,
    directory: Path,
    thread_settings: ThreadSettings,
    continuation: _Continuation,
    *prompts: str,
) -> None:
    """Hold one conversation for each prompt, as if the wake word began each."""
    agent = Agent(model=model)
    store = ThreadStore(directory / "threads.sqlite3")
    async with asyncio.timeout(5), store:
        live_thread = LiveThread(
            agent, store, thread_settings, thread_continuation=continuation
        )
        for prompt in prompts:
            try:
                answer = await live_thread.start(prompt)
                async with aclosing(answer) as stream:
                    async for _ in stream:
                        pass
            finally:
                await live_thread.close()


def _dialogue(request: ModelRequest) -> list[str]:
    return [
        message.text
        for message in request.messages
        if isinstance(message, UserMessage | AssistantMessage)
        and message.text
        and not is_conversation_notice(message)
    ]
