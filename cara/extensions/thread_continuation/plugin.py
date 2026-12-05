import asyncio
import logging
from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from datetime import timedelta
from enum import StrEnum

from harnessed import Plugin, PluginScope
from harnessed.models import Model
from harnessed.tracing import record, traced

from cara.llms import classify
from cara.threads import THREAD_CONTINUATION, MessageRole, StoredMessage

logger = logging.getLogger(__name__)

_INSTRUCTIONS = (
    "Cara is a voice assistant at home. After a pause, the user has called her "
    "again. Decide whether what they say now goes on with the earlier "
    "conversation or begins a new one. Answer continue when it refers back to "
    "the earlier conversation or only makes sense with it, such as “And "
    "tomorrow?”, “Make it a bit brighter.”, “Yes, do that.” or a question about "
    "what Cara said. Answer new when it stands on its own, even when it is about "
    "a similar subject. When in doubt, answer continue."
)
# Every message is cut to this length; the gist is enough to judge.
_MAX_MESSAGE_CHARACTERS = 300
# The answer waits for the judgement, so a slow one continues the thread.
_TIMEOUT_SECONDS = 2.0
_VERDICT = "cara.thread_continuation.verdict"
_RAW_TEXT = "cara.thread_continuation.raw_text"


class _Judgement(StrEnum):
    CONTINUE = "continue"
    NEW = "new"


class ThreadContinuationJudge(Plugin):
    """Judge by the user's first words whether they go on with the last thread.

    After a pause of at least ``ask_after``, a quick model compares what the
    user says with the thread's last messages. A new subject starts a fresh
    thread, so the answer is not weighed down by an exchange that is over.
    When the model is unsure, slow or fails, the thread continues: losing the
    context of a follow-up is worse than carrying an old one along.
    """

    def __init__(self, judgement_model: Model, *, ask_after: timedelta) -> None:
        super().__init__()
        self._judgement_model = judgement_model
        self._ask_after = ask_after

    async def setup(self, scope: PluginScope) -> None:
        # Keep the provider's HTTP connection pool warm between conversations.
        if isinstance(self._judgement_model, AbstractAsyncContextManager):
            await scope.enter(self._judgement_model)
        scope.provide(THREAD_CONTINUATION, self._continues)

    @traced
    async def _continues(
        self, prompt: str, recent: Sequence[StoredMessage], pause: timedelta
    ) -> bool:
        if pause < self._ask_after:
            return True
        text = _judged_text(prompt, recent, pause)
        try:
            async with asyncio.timeout(_TIMEOUT_SECONDS):
                classification = await classify(
                    self._judgement_model, _INSTRUCTIONS, text, _Judgement
                )
        except Exception:  # noqa: BLE001 -- any failure must leave the thread going on
            logger.warning("Could not judge whether the thread goes on", exc_info=True)
            record(**{_VERDICT: "failed"})
            return True
        label = classification.label
        verdict = "unclear" if label is None else label
        record(**{_VERDICT: verdict, _RAW_TEXT: classification.written})
        return label is not _Judgement.NEW


def _judged_text(prompt: str, recent: Sequence[StoredMessage], pause: timedelta) -> str:
    minutes = round(pause.total_seconds() / 60)
    lines = [f"The earlier conversation, which ended {minutes} minutes ago:"]
    for message in recent:
        speaker = "User" if message.role is MessageRole.USER else "Cara"
        lines.append(f"{speaker}: {_shortened(message.text)}")
    lines.append("")
    lines.append(f"What the user says now: {prompt}")
    return "\n".join(lines)


def _shortened(text: str) -> str:
    if len(text) <= _MAX_MESSAGE_CHARACTERS:
        return text
    return text[:_MAX_MESSAGE_CHARACTERS].rstrip() + " …"
