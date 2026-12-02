import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AsyncExitStack

import pytest
from doubles import Calculator
from harnessed import Agent, Plugin, hook, tool
from harnessed.events import InboxAddedEvent, TextDeltaEvent, TurnEndedEvent
from harnessed.kernel import Scope
from harnessed.models import (
    ModelChunk,
    ModelRequest,
    ModelResponse,
    ToolMessage,
    UserMessage,
)
from harnessed.runtime.hooks import SessionAppended
from harnessed.testing import CallbackModel, ScriptedModel, call

from cara import Conversation
from cara.audio import AudioFormat, AudioFrame
from cara.extensions.acknowledgements import SpokenAcknowledgements
from cara.speech import FinalTranscript, SpeechDetected
from cara.voice import ACKNOWLEDGE, ActivationKind
from cara.voice import spoken as backend
from cara.voice.spoken import SpokenTurns


class _Transcriber:
    async def recognize(
        self, audio: AsyncIterator[bytes]
    ) -> AsyncGenerator[SpeechDetected | FinalTranscript]:
        async for frame in audio:
            yield SpeechDetected()
            yield FinalTranscript(frame.decode())


class _Synthesizer:
    output_format = AudioFormat()

    async def synthesize(self, phrases: AsyncIterator[str]) -> AsyncGenerator[bytes]:
        async for phrase in phrases:
            yield phrase.encode()


class _TrainSearch(Plugin):
    def __init__(
        self,
        started: asyncio.Event,
        release: asyncio.Event,
        finished: asyncio.Event,
        *,
        hold_result: bool,
    ) -> None:
        super().__init__()
        self._started = started
        self._release = release
        self._finished = finished
        self._follow_up_admitted = asyncio.Event()
        self._hold_result = hold_result

    @tool(readonly=True)
    async def connections(self) -> str:
        """Find trains to Hamburg."""
        self._started.set()
        await self._release.wait()
        return "08:00 direct, 09:00 with transfer"

    @hook(SessionAppended)
    async def _turn_finished(self, event: SessionAppended) -> None:
        if isinstance(event.event, TurnEndedEvent):
            self._finished.set()
            if self._hold_result:
                # The turn has committed, but its result handle is still pending.
                await self._follow_up_admitted.wait()
        elif isinstance(event.event, InboxAddedEvent) and self._finished.is_set():
            self._follow_up_admitted.set()


@pytest.mark.parametrize("finish_during_capture", [False, True])
@pytest.mark.parametrize("steering_only", [False, True])
def test_spoken_corrections_steer_one_running_search(
    finish_during_capture: bool,
    steering_only: bool,
) -> None:
    async def run() -> None:
        started, release = asyncio.Event(), asyncio.Event()
        finished = asyncio.Event()
        search = _TrainSearch(
            started, release, finished, hold_result=finish_during_capture
        )
        responses: list[str | ModelResponse] = [call(_TrainSearch.connections)]
        if finish_during_capture:
            responses.append("Two trains available.")
        responses.append("08:00 direct.")
        model = ScriptedModel(responses)
        agent = Agent(model=model, plugins=[search])
        conversation = Conversation(agent)
        fmt = AudioFormat()
        recognizer = _Transcriber()
        synthesizer = _Synthesizer()
        confirmations = {
            "Direct only.": "I'll look for direct trains.",
            "Before noon.": "Understood, before noon.",
        }
        feedback_cancelled = asyncio.Event()

        async def feedback(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
            utterance = request.messages[-1]
            if utterance.text not in confirmations:
                yield ModelChunk(text="SKIP")
                return
            if finish_during_capture:
                try:
                    await asyncio.Future()
                finally:
                    feedback_cancelled.set()
            yield ModelChunk(text=confirmations[utterance.text])

        feedback_model = CallbackModel(feedback)
        acknowledgements = SpokenAcknowledgements(
            feedback_model, steering_only=steering_only
        )
        async with asyncio.timeout(5), Scope() as scope, AsyncExitStack() as resources:
            await scope.install([acknowledgements], strict=True)
            turns = SpokenTurns(
                fmt,
                recognizer,
                synthesizer,
                conversation,
                1,
                acknowledge=scope.get(ACKNOWLEDGE),
            )
            resources.push_async_callback(turns.close)
            audio = turns.output_audio()
            request = backend.StartTurn(ActivationKind.MANUAL)
            turn = (await turns.start_turn(request)).turn
            frame = AudioFrame(0, b"Find trains to Hamburg.")
            await turns.send_input(turn, frame)
            await started.wait()
            corrections = ["Direct only."]
            if not finish_during_capture:
                corrections.append("Before noon.")
            for sequence, correction in enumerate(corrections, start=1):
                await turns.interrupt(turn, sequence)
                interruption = backend.StartTurn(ActivationKind.BARGE_IN)
                turn = (await turns.start_turn(interruption)).turn
                if finish_during_capture:
                    release.set()
                    await finished.wait()
                frame = AudioFrame(sequence, correction.encode())
                await turns.send_input(turn, frame)
                if not finish_during_capture:
                    expected = (confirmations[correction] + " ").encode()
                    assert await anext(audio) == backend.BackendAudioFrame(
                        turn, expected
                    )
            release.set()
            spoken = bytearray()
            async for chunk in audio:
                if isinstance(chunk, backend.BackendAudioEnd):
                    assert chunk.turn == turn
                    break
                assert chunk.turn == turn
                spoken.extend(chunk.pcm)
            assert spoken == b"08:00 direct."
            if finish_during_capture:
                await feedback_cancelled.wait()
            feedback_inputs = [r.messages[-1].text for r in feedback_model.requests]
            assert feedback_inputs == (
                corrections
                if steering_only
                else ["Find trains to Hamburg.", *corrections]
            )
            for request in feedback_model.requests[-len(corrections) :]:
                assert len(request.messages) == 2
                assert "changed detail" in request.messages[0].text
                assert not request.tools
                assert request.settings.provider_options == (
                    {} if steering_only else {"openai_reasoning_effort": "none"}
                )
            assert len(model.requests) == (3 if finish_during_capture else 2)
            messages = [message.text for message in model.requests[-1].messages]
            assert "Find trains to Hamburg." in messages
            assert all(correction in messages for correction in corrections)
            assert "08:00 direct, 09:00 with transfer" in messages

    asyncio.run(run())


def test_correction_reaches_the_running_model_turn_before_it_finishes() -> None:
    async def run() -> None:
        finish_draft = asyncio.Event()
        correction = "Only direct trains."

        async def answer(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
            if any(message.text == correction for message in request.messages):
                yield ModelChunk(text="The direct train leaves at eight.")
                return
            yield ModelChunk(text="There are two options. ")
            await finish_draft.wait()
            yield ModelChunk(text="One requires a transfer.")

        model = CallbackModel(answer)
        agent = Agent(model=model)
        conversation = Conversation(agent)
        async with asyncio.timeout(5), AsyncExitStack() as resources:
            resources.push_async_callback(conversation.close)
            async with conversation.stream("Find trains to Hamburg.") as stream:
                async for event in stream:
                    if isinstance(event, TextDeltaEvent):
                        break
                conversation.detach_playback()
            async with conversation.steer(correction) as stream:
                finish_draft.set()
                spoken = [
                    event.text
                    async for event in stream
                    if isinstance(event, TextDeltaEvent)
                ]
            assert "".join(spoken) == "The direct train leaves at eight."
            assert len(model.requests) == 2
            assert any(
                "One requires a transfer." in message.text
                for message in model.requests[-1].messages
            )

    asyncio.run(run())


@pytest.mark.parametrize(
    "outcome", ["feedback", "answer", "interrupt", "error", "skip"]
)
def test_acknowledgement_races_the_answer_in_one_voice_turn(outcome: str) -> None:
    async def run() -> None:
        main_started, feedback_started = asyncio.Event(), asyncio.Event()
        release_answer, release_feedback = asyncio.Event(), asyncio.Event()
        main_closed, feedback_closed = asyncio.Event(), asyncio.Event()
        question = "Regnet es heute in Köln?"
        preamble = "Ich schau nach dem Regen in Köln."

        async def answer(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
            main_started.set()
            try:
                await release_answer.wait()
                yield ModelChunk(text="Heute bleibt es trocken.")
            finally:
                main_closed.set()

        async def acknowledge(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
            assert request.settings.provider_options == {
                "openai_reasoning_effort": "none"
            }
            assert not request.tools
            assert request.messages[-1].text == question
            feedback_started.set()
            try:
                await release_feedback.wait()
                if outcome == "error":
                    raise ConnectionError("feedback unavailable")
                yield ModelChunk(
                    text="SKIP" if outcome == "skip" else preamble + "SKIP"
                )
            finally:
                feedback_closed.set()

        main_model = CallbackModel(answer)
        agent = Agent(model=main_model)
        conversation = Conversation(agent)
        feedback_model = CallbackModel(acknowledge)
        plugin = SpokenAcknowledgements(feedback_model)
        async with asyncio.timeout(5), Scope() as scope, AsyncExitStack() as resources:
            await scope.install([plugin], strict=True)
            resources.push_async_callback(conversation.close)
            audio_format = AudioFormat()
            transcriber = _Transcriber()
            synthesizer = _Synthesizer()
            turns = SpokenTurns(
                audio_format,
                transcriber,
                synthesizer,
                conversation,
                1,
                acknowledge=scope.get(ACKNOWLEDGE),
            )
            resources.push_async_callback(turns.close)
            request = backend.StartTurn(ActivationKind.MANUAL)
            turn = (await turns.start_turn(request)).turn
            frame = AudioFrame(0, question.encode())
            await turns.send_input(turn, frame)
            audio = turns.output_audio()
            await asyncio.gather(main_started.wait(), feedback_started.wait())
            if outcome == "interrupt":
                await turns.interrupt(turn, 1)
                await turns.close()
            else:
                if outcome != "answer":
                    release_feedback.set()
                    await feedback_closed.wait()
                if outcome == "feedback":
                    assert await anext(audio) == backend.BackendAudioFrame(
                        turn, (preamble + " ").encode()
                    )
                release_answer.set()
                assert await anext(audio) == backend.BackendAudioFrame(
                    turn, b"Heute bleibt es trocken."
                )
                assert await anext(audio) == backend.BackendAudioEnd(turn)
            await asyncio.gather(main_closed.wait(), feedback_closed.wait())

    asyncio.run(run())


def test_stream_interrupt_follow_up_and_idle_conversation_boundary() -> None:
    async def run() -> None:
        cancelled = asyncio.Event()

        async def answer(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
            messages = [m.text for m in request.messages if isinstance(m, UserMessage)]
            if messages[-1] == "pause":
                yield ModelChunk(reasoning="silent", text="Sitzung 1. ")
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
            else:
                if "pause" in messages:
                    assert any(
                        "Playback may be incomplete" in text for text in messages
                    )
                prefix = "Sitzung 1. " if "pause" in messages else "Sitzung 2. "
                yield ModelChunk(text=prefix)
                yield ModelChunk(text="Hallo")

        model = CallbackModel(answer)
        agent = Agent(model=model)
        conversation = Conversation(agent)
        async with AsyncExitStack() as resources:
            resources.push_async_callback(conversation.close)
            fmt = AudioFormat()
            transcriber = _Transcriber()
            synthesizer = _Synthesizer()
            voice_backend = SpokenTurns(
                fmt, transcriber, synthesizer, conversation, 0.25
            )
            resources.push_async_callback(voice_backend.close)
            audio = voice_backend.output_audio()
            updates = voice_backend.events()

            request = backend.StartTurn(ActivationKind.MANUAL)
            started = await voice_backend.start_turn(request)
            frame = AudioFrame(0, b"pause")
            await voice_backend.send_input(started.turn, frame)
            # The model waits for cancellation. First PCM must arrive while
            # the prompt is still open, and thought chunks must stay silent.
            assert await anext(audio) == backend.BackendAudioFrame(
                started.turn, b"Sitzung 1. "
            )
            await voice_backend.interrupt(started.turn, 1)
            replacement = await voice_backend.start_turn(request)
            frame = AudioFrame(1, b"Hallo")
            await voice_backend.send_input(replacement.turn, frame)
            assert await anext(audio) == backend.BackendAudioFrame(
                replacement.turn, b"Sitzung 1. "
            )
            assert await anext(audio) == backend.BackendAudioFrame(
                replacement.turn, b"Hallo"
            )
            assert await anext(audio) == backend.BackendAudioEnd(replacement.turn)
            assert cancelled.is_set()

            await voice_backend.playback_completed(replacement.turn)
            async for event in updates:
                if isinstance(event, backend.TurnStarted):
                    follow_up = event.turn
                    break
            assert await anext(updates) == backend.TurnDiscarded(follow_up)
            assert await anext(updates) == backend.ConversationEnded("inactivity")
            fresh = await voice_backend.start_turn(request)
            await voice_backend.send_input(fresh.turn, frame)
            assert await anext(audio) == backend.BackendAudioFrame(
                fresh.turn, b"Sitzung 2. "
            )

    async def bounded_run() -> None:
        async with asyncio.timeout(15):
            await run()

    asyncio.run(bounded_run())


def test_barge_in_after_model_completion_keeps_tool_result_and_marks_playback() -> None:
    async def run() -> None:
        calculator = Calculator()
        model = ScriptedModel([call(Calculator.add, left=2, right=3), "Five.", "Yes."])
        agent = Agent(model=model, plugins=[calculator])
        conversation = Conversation(agent)
        fmt = AudioFormat()
        recognizer = _Transcriber()
        synthesizer = _Synthesizer()
        turns = SpokenTurns(fmt, recognizer, synthesizer, conversation, 1)
        request = backend.StartTurn(ActivationKind.MANUAL)
        async with AsyncExitStack() as resources:
            resources.push_async_callback(conversation.close)
            resources.push_async_callback(turns.close)
            audio = turns.output_audio()
            first = await turns.start_turn(request)
            frame = AudioFrame(0, b"What is two plus three?")
            await turns.send_input(first.turn, frame)
            assert await anext(audio) == backend.BackendAudioFrame(first.turn, b"Five.")
            assert await anext(audio) == backend.BackendAudioEnd(first.turn)
            # All PCM has been generated, but the speaker hasn't acknowledged playback.
            await turns.interrupt(first.turn, 1)
            interruption = backend.StartTurn(ActivationKind.BARGE_IN)
            follow_up = await turns.start_turn(interruption)
            frame = AudioFrame(1, b"Was that five?")
            await turns.send_input(follow_up.turn, frame)
            assert await anext(audio) == backend.BackendAudioFrame(
                follow_up.turn, b"Yes."
            )
            assert await anext(audio) == backend.BackendAudioEnd(follow_up.turn)
            history = model.requests[-1].messages
            assert [m.text for m in history if isinstance(m, ToolMessage)] == ["5"]
            assert any(
                isinstance(m, UserMessage) and "Playback may be incomplete" in m.text
                for m in history
            )

    async def bounded_run() -> None:
        async with asyncio.timeout(5):
            await run()

    asyncio.run(bounded_run())


def test_an_assistant_turn_answers_the_prompt_then_listens_for_a_reply() -> None:
    async def run() -> None:
        model = ScriptedModel(["Zeit fuer den Tee."])
        agent = Agent(model=model)
        conversation = Conversation(agent)
        async with AsyncExitStack() as resources:
            resources.push_async_callback(conversation.close)
            voice_backend = SpokenTurns(
                AudioFormat(), _Transcriber(), _Synthesizer(), conversation, 0.25
            )
            resources.push_async_callback(voice_backend.close)
            audio = voice_backend.output_audio()
            updates = voice_backend.events()

            started = await voice_backend.start_assistant_turn("Reminder: tea")

            assert await anext(audio) == backend.BackendAudioFrame(
                started.turn, b"Zeit fuer den Tee."
            )
            assert await anext(audio) == backend.BackendAudioEnd(started.turn)
            (request,) = model.requests
            assert [m.text for m in request.messages if isinstance(m, UserMessage)] == [
                "Reminder: tea"
            ]

            await voice_backend.playback_completed(started.turn)
            *lifecycle, follow_up = [await anext(updates) for _ in range(4)]
            assert lifecycle == [
                backend.ConversationStarted(),
                backend.AssistantTextStarted(started.turn),
                backend.TurnCompleted(started.turn),
            ]
            assert isinstance(follow_up, backend.TurnStarted)

    async def bounded_run() -> None:
        async with asyncio.timeout(5):
            await run()

    asyncio.run(bounded_run())


def test_output_only_room_announcement_plays_the_exact_words_then_closes() -> None:
    async def run() -> None:
        model = ScriptedModel([])
        agent = Agent(model=model)
        conversation = Conversation(agent)
        audio_format = AudioFormat()
        transcriber = _Transcriber()
        synthesizer = _Synthesizer()
        turns = SpokenTurns(audio_format, transcriber, synthesizer, conversation, 1)
        async with asyncio.timeout(3), AsyncExitStack() as resources:
            resources.push_async_callback(turns.close)
            started = await turns.start_assistant_turn(
                "Dinner is ready.", room_id="hall", follow_up=False, verbatim=True
            )
            audio = turns.output_audio()
            assert await anext(audio) == backend.BackendAudioFrame(
                started.turn, b"Dinner is ready."
            )
            assert await anext(audio) == backend.BackendAudioEnd(started.turn)
            await turns.playback_completed(started.turn)
            events = turns.events()
            lifecycle = [await anext(events) for _ in range(4)]
            assert lifecycle[-1] == backend.ConversationEnded("completed")
            assert model.requests == []

    asyncio.run(run())
