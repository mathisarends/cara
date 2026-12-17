import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from harnessed.events import (
    ModelRequestedEvent,
    TextDeltaEvent,
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
)
from harnessed.events.stream import StreamItem
from harnessed.models import InputOrigin, ModelInfo, ModelRequest
from harnessed.tracing import Span

from cara.agent import LiveThread, ProactivePrompts, PromptActivation, StreamedText
from cara.threads import ThreadStore
from cara.voice import (
    VOICE_FIRST_TEXT_MS,
    Acknowledge,
    AcknowledgementOutcome,
    RecordingRole,
    record_acknowledgement,
    record_heard,
    record_spoken,
    record_thread,
    voice_turn_span,
)

from .request_text import request_text
from .terminal import ChatTerminal

logger = logging.getLogger(__name__)

# How long a turn's end waits for an acknowledgement the answer overtook.
_LATE_ACKNOWLEDGEMENT_SECONDS = 5.0
_HELP = (
    "/new starts a new thread, /prompt saves what the model saw in its latest "
    "request, /quit ends the chat."
)


class ChatConversation:
    """Run typed turns and the turns Cara starts herself, one at a time.

    A typed line stands in for the transcript of a voice turn: it runs on the
    live thread inside a voice turn span, so the trace holds what was typed,
    what Cara would have said aloud and what in it would sound wrong. As in a
    voice turn, a short acknowledgement comes first when it is ready before
    the answer. A due
    reminder or a finished background task starts a turn of Cara's own
    between typed lines. Once the input has ended, the conversation stays
    ``wait`` long for such turns.
    """

    def __init__(
        self,
        live_thread: LiveThread,
        terminal: ChatTerminal,
        thread_store: ThreadStore,
        *,
        acknowledge: Acknowledge | None,
        request_path: Path,
        wait: timedelta,
    ) -> None:
        self._live_thread = live_thread
        self._terminal = terminal
        self._thread_store = thread_store
        self._acknowledge = acknowledge
        self._request_path = request_path
        self._wait = wait
        self._conversation_id = uuid4()
        self._last_request: ModelRequest | None = None

    async def run(self, proactive_prompts: ProactivePrompts) -> None:
        prompts = proactive_prompts.prompts()
        async with aclosing(prompts):
            next_prompt = asyncio.ensure_future(anext(prompts))
            try:
                next_prompt = await self._converse(prompts, next_prompt)
                await self._linger(prompts, next_prompt)
            finally:
                next_prompt.cancel()
                await asyncio.gather(next_prompt, return_exceptions=True)

    async def _converse(
        self,
        prompts: AsyncIterator[PromptActivation],
        next_prompt: asyncio.Future[PromptActivation],
    ) -> asyncio.Future[PromptActivation]:
        next_line: asyncio.Future[str | None] | None = None
        while True:
            if next_line is None:
                next_line = asyncio.ensure_future(self._terminal.next_line())
            waiting = (next_line, next_prompt)
            await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            if next_prompt.done():
                # A line typed meanwhile stays pending for the next round.
                if not next_line.done():
                    next_line.cancel()
                    next_line = None
                await self._prompted_turn(next_prompt.result())
                next_prompt = asyncio.ensure_future(anext(prompts))
                continue
            line = next_line.result()
            next_line = None
            if line is None or not await self._handle(line):
                return next_prompt

    async def _linger(
        self,
        prompts: AsyncIterator[PromptActivation],
        next_prompt: asyncio.Future[PromptActivation],
    ) -> None:
        if self._wait <= timedelta():
            return
        seconds = self._wait.total_seconds()
        self._terminal.note(f"Waiting {seconds:g} s for reminders and results.")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        while (remaining := deadline - loop.time()) > 0:
            done, _ = await asyncio.wait((next_prompt,), timeout=remaining)
            if not done:
                return
            await self._prompted_turn(next_prompt.result())
            next_prompt = asyncio.ensure_future(anext(prompts))

    async def _handle(self, line: str) -> bool:
        """Act on a typed line; False ends the chat."""
        text = line.strip()
        if not text:
            return True
        if not self._terminal.interactive:
            self._terminal.user(text)
        match text.split()[0].lower():
            case "/quit" | "/exit":
                return False
            case "/new":
                await self._thread_store.start_thread()
                await self._live_thread.close()
                self._conversation_id = uuid4()
                self._terminal.note("The next message starts a new thread.")
            case "/prompt":
                self._save_request()
            case "/help":
                self._terminal.note(_HELP)
            case command if command.startswith("/"):
                self._terminal.error(f"Unknown command {command}. {_HELP}")
            case _:
                await self._turn(text, RecordingRole.USER)
        return True

    async def _prompted_turn(self, activation: PromptActivation) -> None:
        self._terminal.proactive(activation.prompt)
        if activation.verbatim:
            # An announcement is read out as given; the thread never sees it.
            self._announce(activation.prompt)
            activation.finish(delivered=True)
            return
        await self._live_thread.stop()
        delivered = await self._turn(activation.prompt, RecordingRole.ASSISTANT)
        activation.finish(delivered=delivered)

    async def _turn(self, text: str, initiated_by: RecordingRole) -> bool:
        """Run one turn on the live thread and show it; False when it failed."""
        turn = _ChatTurn(self._terminal, self._live_thread)
        try:
            with voice_turn_span(
                uuid4(),
                conversation_id=self._conversation_id,
                room_id=None,
                initiated_by=initiated_by,
            ) as turn_span:
                acknowledgement = None
                if initiated_by is RecordingRole.USER:
                    record_heard(turn_span, text, None)
                    if self._acknowledge is not None:
                        acknowledged = self._acknowledge(text)
                        acknowledgement = asyncio.create_task(acknowledged)
                try:
                    origin = (
                        InputOrigin.USER
                        if initiated_by is RecordingRole.USER
                        else InputOrigin.APPLICATION
                    )
                    updates = await self._live_thread.start(text, origin=origin)
                    thread_id = self._live_thread.thread_id
                    if thread_id is not None:
                        record_thread(turn_span, thread_id)
                    await turn.follow(updates, acknowledgement)
                finally:
                    turn.finish(turn_span)
        except Exception as failure:  # noqa: BLE001 -- a failed turn must not end the chat
            self._terminal.error(f"{type(failure).__name__}: {failure}")
            return False
        finally:
            if turn.last_request is not None:
                self._last_request = turn.last_request
        return True

    def _announce(self, text: str) -> None:
        with voice_turn_span(
            uuid4(),
            conversation_id=self._conversation_id,
            room_id=None,
            initiated_by=RecordingRole.ASSISTANT,
        ) as turn_span:
            self._terminal.spoken(text)
            findings = record_spoken(turn_span, text)
            self._terminal.findings(findings)

    def _save_request(self) -> None:
        request = self._last_request
        if request is None:
            self._terminal.note("Send a message first; /prompt saves its request.")
            return
        text = request_text(request)
        self._request_path.parent.mkdir(parents=True, exist_ok=True)
        self._request_path.write_text(text, encoding="utf-8")
        self._terminal.note(
            f"Saved the latest request ({len(text):,} characters) to {self._request_path}"
        )


class _ChatTurn:
    """Show a turn's updates as they come and note in its span what was said."""

    def __init__(self, terminal: ChatTerminal, live_thread: LiveThread) -> None:
        self._terminal = terminal
        self._live_thread = live_thread
        loop = asyncio.get_running_loop()
        self._clock = loop.time
        self._started = loop.time()
        self._first_text: float | None = None
        self._acknowledgement: asyncio.Task[str | None] | None = None
        self._acknowledged: str | None = None
        # What became of the acknowledgement, its text and when it settled.
        self._acknowledgement_outcome: AcknowledgementOutcome | None = None
        self._acknowledgement_text: str | None = None
        self._acknowledgement_ms = 0.0
        self._answering = False
        self._streamed_text = StreamedText()
        # The text of each model step, which voice reads out one after another.
        self._steps: list[list[str]] = []
        self._tool_calls = 0
        self._model: str | None = None
        self.last_request: ModelRequest | None = None

    async def follow(
        self,
        updates: AsyncGenerator[StreamItem[None]],
        acknowledgement: asyncio.Task[str | None] | None,
    ) -> None:
        """Show the updates; ``acknowledgement`` is spoken if it beats the answer."""
        self._acknowledgement = acknowledgement
        if acknowledgement is not None:
            acknowledgement.add_done_callback(self._speak_acknowledgement)
        try:
            async with aclosing(updates) as stream:
                async for update in stream:
                    self._show(update)
        finally:
            if acknowledgement is not None:
                await _settled(acknowledgement)
                # Still unfinished when the turn ended.
                self._settle(AcknowledgementOutcome.LATE, None)

    def finish(self, turn_span: Span) -> None:
        outcome = self._acknowledgement_outcome
        if outcome is not None:
            record_acknowledgement(
                turn_span, outcome, self._acknowledgement_text, self._acknowledgement_ms
            )
        texts = [self._acknowledged or ""]
        texts.extend("".join(step) for step in self._steps)
        spoken = " ".join(text.strip() for text in texts if text.strip())
        if spoken:
            findings = record_spoken(turn_span, spoken)
            self._terminal.findings(findings)
        first_text_ms = None
        if self._first_text is not None:
            first_text_ms = round((self._first_text - self._started) * 1000)
            turn_span.set_attribute(VOICE_FIRST_TEXT_MS, first_text_ms)
        summary = _summary(
            len(self._steps),
            self._tool_calls,
            self._clock() - self._started,
            first_text_ms,
        )
        if outcome is not None:
            summary += " · " + _acknowledgement_note(
                outcome, self._acknowledgement_text, self._acknowledgement_ms
            )
        if self._model is not None:
            summary += f" · {self._model}"
        self._terminal.note(summary)

    def _show(self, update: StreamItem[None]) -> None:
        match update:
            case ModelRequestedEvent(request=request, model=model):
                self.last_request = request
                self._model = _model_name(model)
                self._steps.append([])
            case TextDeltaEvent():
                text = self._streamed_text.format_delta(update)
                if text.strip() and not self._answering:
                    self._begin_answer()
                if self._steps:
                    self._steps[-1].append(text)
                self._terminal.spoken(text)
            case ToolCallRequestedEvent(call=call):
                self._tool_calls += 1
                self._terminal.tool_requested(call.name, dict(call.arguments))
            case ToolCallFinishedEvent(call=call, result=result):
                self._terminal.tool_finished(call.name, result.status, result.text)

    def _begin_answer(self) -> None:
        # An acknowledgement that comes after this is late: voice would drop it.
        # Unlike voice, the chat lets it finish to show what it would have said.
        self._answering = True
        if self._first_text is None:
            self._first_text = self._clock()

    def _speak_acknowledgement(self, acknowledgement: asyncio.Task[str | None]) -> None:
        if acknowledgement.cancelled():
            return
        error = acknowledgement.exception()
        if error is not None:
            logger.warning("Could not generate spoken feedback", exc_info=error)
            self._settle(AcknowledgementOutcome.FAILED, None)
            return
        feedback = acknowledgement.result()
        if not feedback:
            self._settle(AcknowledgementOutcome.SILENT, None)
            return
        if self._answering:
            self._settle(AcknowledgementOutcome.LATE, feedback)
            return
        self._settle(AcknowledgementOutcome.SPOKEN, feedback)
        self._acknowledged = feedback
        self._live_thread.acknowledged(feedback)
        self._first_text = self._clock()
        self._terminal.spoken(feedback + " ")

    def _settle(self, outcome: AcknowledgementOutcome, text: str | None) -> None:
        if self._acknowledgement_outcome is not None:
            return
        self._acknowledgement_outcome = outcome
        self._acknowledgement_text = text
        self._acknowledgement_ms = (self._clock() - self._started) * 1000


async def _settled(acknowledgement: asyncio.Task[str | None]) -> None:
    """Give a late acknowledgement a moment to finish, then cancel it."""
    await asyncio.wait({acknowledgement}, timeout=_LATE_ACKNOWLEDGEMENT_SECONDS)
    acknowledgement.cancel()
    await asyncio.gather(acknowledgement, return_exceptions=True)


def _acknowledgement_note(
    outcome: AcknowledgementOutcome, text: str | None, settled_ms: float
) -> str:
    note = f"ack {outcome.value} {settled_ms / 1000:.1f} s"
    if outcome is AcknowledgementOutcome.LATE and text:
        # What the answer beat, to judge whether it would have helped.
        note += f": {text}"
    return note


def _summary(
    steps: int, tool_calls: int, seconds: float, first_text_ms: int | None
) -> str:
    parts = [
        f"{steps} step{'' if steps == 1 else 's'}",
        f"{tool_calls} tool call{'' if tool_calls == 1 else 's'}",
        f"{seconds:.1f} s",
    ]
    if first_text_ms is not None:
        parts.append(f"first words after {first_text_ms / 1000:.1f} s")
    return " · ".join(parts)


def _model_name(model: ModelInfo) -> str:
    if model.provider is None:
        return model.name
    return f"{model.provider}:{model.name}"
