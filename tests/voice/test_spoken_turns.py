import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AsyncExitStack, aclosing

import pytest
from doubles import (
    Calculator,
    MemoryRecorder,
    TextSynthesizer,
    TextTranscriber,
    user_texts,
)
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

from cara import LiveThread, ThreadState
from cara.audio import AudioFormat, AudioFrame
from cara.commands import CommandOutcome, RecognizedCommand
from cara.extensions.acknowledgements import SpokenAcknowledgements
from cara.speech import (
    FinalTranscript,
    LikelyTranscript,
    RecognitionEvent,
    SpeechDetected,
    SpeechResumed,
)
from cara.threads import ThreadStore
from cara.voice import (
    ACKNOWLEDGE,
    ActivationKind,
    EarlyResponse,
    RecordingRole,
)
from cara.voice import spoken as backend
from cara.voice.spoken import SpokenTurns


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


@pytest.mark.parametrize("committed_before_barge_in", [False, True])
@pytest.mark.parametrize("steering_only", [False, True])
def test_spoken_corrections_steer_one_running_search(
    committed_before_barge_in: bool,
    steering_only: bool,
) -> None:
    async def run() -> None:
        started, release = asyncio.Event(), asyncio.Event()
        finished = asyncio.Event()
        search = _TrainSearch(
            started, release, finished, hold_result=committed_before_barge_in
        )
        responses: list[str | ModelResponse] = [call(_TrainSearch.connections)]
        if committed_before_barge_in:
            responses.append("Two trains available.")
        responses.append("08:00 direct.")
        model = ScriptedModel(responses)
        agent = Agent(model=model, plugins=[search])
        live_thread = LiveThread(agent)
        fmt = AudioFormat()
        recognizer = TextTranscriber()
        synthesizer = TextSynthesizer()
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
            if committed_before_barge_in:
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
                live_thread,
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
            if committed_before_barge_in:
                # The turn has committed, but the user still hears its answer.
                release.set()
                await finished.wait()
                assert await anext(audio) == backend.BackendAudioFrame(
                    turn, b"Two trains available."
                )
            else:
                corrections.append("Before noon.")
            for sequence, correction in enumerate(corrections, start=1):
                await turns.interrupt(turn, backend.Interruption(sequence, 0.0))
                interruption = backend.StartTurn(ActivationKind.BARGE_IN)
                turn = (await turns.start_turn(interruption)).turn
                frame = AudioFrame(sequence, correction.encode())
                await turns.send_input(turn, frame)
                if not committed_before_barge_in:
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
            if committed_before_barge_in:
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
            assert len(model.requests) == (3 if committed_before_barge_in else 2)
            messages = [message.text for message in model.requests[-1].messages]
            assert "Find trains to Hamburg." in messages
            assert all(correction in messages for correction in corrections)
            assert "08:00 direct, 09:00 with transfer" in messages

    asyncio.run(run())


class _ScriptedRecognition:
    """Recognition events that the test releases one by one."""

    def __init__(self) -> None:
        self.events: asyncio.Queue[RecognitionEvent] = asyncio.Queue()

    async def recognize(
        self, audio: AsyncIterator[bytes]
    ) -> AsyncGenerator[RecognitionEvent]:
        while True:
            event = await self.events.get()
            yield event
            if isinstance(event, FinalTranscript):
                return


class _Lights(Plugin):
    def __init__(self, switched_on: list[str]) -> None:
        super().__init__()
        self._switched_on = switched_on

    @tool
    async def turn_on(self, room: str) -> str:
        """Turn on the light in a room."""
        self._switched_on.append(room)
        return f"The {room} light is on."


@pytest.mark.parametrize("user_went_on", [False, True])
def test_a_speculative_answer_acts_only_once_the_user_has_finished(
    user_went_on: bool,
) -> None:
    async def run() -> None:
        switched_on: list[str] = []
        lights = _Lights(switched_on)
        responses: list[str | ModelResponse] = []
        if user_went_on:
            responses.append(call(_Lights.turn_on, room="living room"))
        responses += [call(_Lights.turn_on, room="hallway"), "The hallway is lit."]
        model = ScriptedModel(responses)
        agent = Agent(model=model, plugins=[lights])
        live_thread = LiveThread(agent)
        recognition = _ScriptedRecognition()
        async with asyncio.timeout(5), AsyncExitStack() as resources:
            resources.push_async_callback(live_thread.close)
            turns = SpokenTurns(
                AudioFormat(),
                recognition,
                TextSynthesizer(),
                live_thread,
                5,
                early_response=EarlyResponse.SPECULATE,
            )
            resources.push_async_callback(turns.close)
            audio = turns.output_audio()
            request = backend.StartTurn(ActivationKind.MANUAL)
            turn = (await turns.start_turn(request)).turn
            likely = "Turn on the light" if user_went_on else "Light the hallway"
            recognition.events.put_nowait(SpeechDetected())
            recognition.events.put_nowait(LikelyTranscript(likely))
            while not model.requests:
                await asyncio.sleep(0.01)
            # The tentative answer already asked for a tool, which must wait.
            await asyncio.sleep(0.05)
            assert switched_on == []

            final = "Turn on the light in the hallway" if user_went_on else likely
            if user_went_on:
                recognition.events.put_nowait(SpeechResumed())
            recognition.events.put_nowait(FinalTranscript(final))
            spoken = bytearray()
            async for chunk in audio:
                if isinstance(chunk, backend.BackendAudioEnd):
                    break
                assert chunk.turn == turn
                spoken.extend(chunk.pcm)

            assert spoken == b"The hallway is lit."
            assert switched_on == ["hallway"]
            assert len(model.requests) == len(responses)
            messages = [message.text for message in model.requests[-1].messages]
            withdrawn = [text for text in messages if "not finished speaking" in text]
            assert len(withdrawn) == (1 if user_went_on else 0)

    asyncio.run(run())


def test_a_paused_turn_waits_for_the_correction_and_streams_only_the_revision() -> None:
    async def run() -> None:
        finish_draft = asyncio.Event()
        correction = "Only direct trains."

        async def answer(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
            if any(message.text == correction for message in request.messages):
                yield ModelChunk(text="The direct train ")
                yield ModelChunk(text="leaves at eight.")
                return
            yield ModelChunk(text="There are two options. ")
            await finish_draft.wait()
            yield ModelChunk(text="One requires a transfer.")

        model = CallbackModel(answer)
        agent = Agent(model=model)
        live_thread = LiveThread(agent)
        async with asyncio.timeout(5), AsyncExitStack() as resources:
            resources.push_async_callback(live_thread.close)
            draft = await live_thread.start("Find trains to Hamburg.")
            async with aclosing(draft) as stream:
                async for event in stream:
                    if isinstance(event, TextDeltaEvent):
                        break
            assert live_thread.state is ThreadState.RUNNING
            with pytest.raises(RuntimeError, match="running"):
                await live_thread.start("Find buses instead.")

            live_thread.pause()
            finish_draft.set()
            # The draft step completes, but the turn must not end without the user.
            await asyncio.sleep(0.05)
            assert live_thread.state is ThreadState.PAUSED
            assert len(model.requests) == 1

            revision = await live_thread.resume(correction)
            async with aclosing(revision) as stream:
                spoken = [
                    event.text
                    async for event in stream
                    if isinstance(event, TextDeltaEvent)
                ]
            assert spoken == ["The direct train ", "leaves at eight."]
            assert live_thread.state is ThreadState.IDLE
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
        live_thread = LiveThread(agent)
        feedback_model = CallbackModel(acknowledge)
        plugin = SpokenAcknowledgements(feedback_model)
        async with asyncio.timeout(5), Scope() as scope, AsyncExitStack() as resources:
            await scope.install([plugin], strict=True)
            resources.push_async_callback(live_thread.close)
            audio_format = AudioFormat()
            transcriber = TextTranscriber()
            synthesizer = TextSynthesizer()
            turns = SpokenTurns(
                audio_format,
                transcriber,
                synthesizer,
                live_thread,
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
                await turns.interrupt(turn, backend.Interruption(1, 0.0))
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
            messages = user_texts(request)
            if messages[-1] == "pause":
                yield ModelChunk(reasoning="silent", text="Sitzung 1. ")
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
            else:
                if "pause" in messages:
                    assert any(
                        "before hearing any of your reply" in text for text in messages
                    )
                prefix = "Sitzung 1. " if "pause" in messages else "Sitzung 2. "
                yield ModelChunk(text=prefix)
                yield ModelChunk(text="Hallo")

        model = CallbackModel(answer)
        agent = Agent(model=model)
        live_thread = LiveThread(agent)
        async with AsyncExitStack() as resources:
            resources.push_async_callback(live_thread.close)
            fmt = AudioFormat()
            transcriber = TextTranscriber()
            synthesizer = TextSynthesizer()
            voice_backend = SpokenTurns(
                fmt, transcriber, synthesizer, live_thread, 0.25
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
            await voice_backend.interrupt(started.turn, backend.Interruption(1, 0.0))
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
            else:
                raise AssertionError("No follow-up turn started")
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


def test_barge_in_after_model_completion_keeps_tool_result_and_notes_what_was_heard() -> (
    None
):
    async def run() -> None:
        calculator = Calculator()
        answer = "Five. That is two plus three."
        model = ScriptedModel([call(Calculator.add, left=2, right=3), answer, "Yes."])
        agent = Agent(model=model, plugins=[calculator])
        live_thread = LiveThread(agent)
        fmt = AudioFormat()
        recognizer = TextTranscriber()
        synthesizer = TextSynthesizer()
        turns = SpokenTurns(fmt, recognizer, synthesizer, live_thread, 1)
        request = backend.StartTurn(ActivationKind.MANUAL)
        async with AsyncExitStack() as resources:
            resources.push_async_callback(live_thread.close)
            resources.push_async_callback(turns.close)
            audio = turns.output_audio()
            first = await turns.start_turn(request)
            frame = AudioFrame(0, b"What is two plus three?")
            await turns.send_input(first.turn, frame)
            spoken = bytearray()
            async for chunk in audio:
                if isinstance(chunk, backend.BackendAudioEnd):
                    break
                spoken.extend(chunk.pcm)
            assert spoken == answer.encode()
            # All PCM has been generated, but only the start of it has played:
            # the test synthesizer makes one byte per character, read at 32 kB/s.
            played_seconds = len("Five. That is tw") / 32_000
            barge_in = backend.Interruption(1, played_seconds)
            await turns.interrupt(first.turn, barge_in)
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
            # The thread keeps the whole answer and learns where the user cut in.
            assert any(m.text == answer for m in history)
            assert any(
                isinstance(m, UserMessage)
                and 'heard your reply only up to "Five. That is"' in m.text
                for m in history
            )

    async def bounded_run() -> None:
        async with asyncio.timeout(5):
            await run()

    asyncio.run(bounded_run())


@pytest.mark.parametrize(
    ("heard_bytes", "notice"),
    [
        # The acknowledgement and the start of a word: none of the answer.
        (len("Ich schau nach. Heu"), "before hearing any of your reply"),
        (len("Ich schau nach. Heute bleibt e"), 'only up to "Heute bleibt"'),
    ],
)
def test_a_spoken_acknowledgement_is_not_part_of_the_heard_reply(
    heard_bytes: int, notice: str
) -> None:
    async def run() -> None:
        question = "Regnet es heute?"
        answer_released = asyncio.Event()

        async def answer(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
            if user_texts(request)[-1] == question:
                await answer_released.wait()
                yield ModelChunk(text="Heute bleibt es trocken.")
            else:
                yield ModelChunk(text="Gut.")

        async def acknowledge(transcript: str, *, steering: bool = False) -> str:
            return "Ich schau nach."

        model = CallbackModel(answer)
        live_thread = LiveThread(Agent(model=model))
        turns = SpokenTurns(
            AudioFormat(),
            TextTranscriber(),
            TextSynthesizer(),
            live_thread,
            1,
            acknowledge=acknowledge,
        )
        async with asyncio.timeout(5), AsyncExitStack() as resources:
            resources.push_async_callback(live_thread.close)
            resources.push_async_callback(turns.close)
            audio = turns.output_audio()
            request = backend.StartTurn(ActivationKind.MANUAL)
            turn = (await turns.start_turn(request)).turn
            await turns.send_input(turn, AudioFrame(0, question.encode()))
            assert await anext(audio) == backend.BackendAudioFrame(
                turn, b"Ich schau nach. "
            )
            answer_released.set()
            while not isinstance(await anext(audio), backend.BackendAudioEnd):
                pass

            # The test synthesizer makes one byte per character, read at 32 kB/s.
            barge_in = backend.Interruption(1, heard_bytes / 32_000)
            await turns.interrupt(turn, barge_in)
            interruption = backend.StartTurn(ActivationKind.BARGE_IN)
            follow_up = (await turns.start_turn(interruption)).turn
            await turns.send_input(follow_up, AudioFrame(1, b"Und morgen?"))
            while not isinstance(await anext(audio), backend.BackendAudioEnd):
                pass

            messages = [message.text for message in model.requests[-1].messages]
            assert sum(notice in text for text in messages) == 1

    asyncio.run(run())


def test_an_assistant_turn_answers_the_prompt_then_listens_for_a_reply() -> None:
    async def run() -> None:
        model = ScriptedModel(["Zeit fuer den Tee."])
        agent = Agent(model=model)
        live_thread = LiveThread(agent)
        async with AsyncExitStack() as resources:
            resources.push_async_callback(live_thread.close)
            voice_backend = SpokenTurns(
                AudioFormat(), TextTranscriber(), TextSynthesizer(), live_thread, 0.25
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
            assert user_texts(request) == ["Reminder: tea"]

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
        live_thread = LiveThread(agent)
        audio_format = AudioFormat()
        transcriber = TextTranscriber()
        synthesizer = TextSynthesizer()
        turns = SpokenTurns(audio_format, transcriber, synthesizer, live_thread, 1)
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


def test_a_recorded_turn_keeps_what_was_heard_and_said_side_by_side() -> None:
    async def run() -> None:
        model = ScriptedModel(["Es ist zwölf."])
        agent = Agent(model=model)
        live_thread = LiveThread(agent)
        recorder = MemoryRecorder()
        turns = SpokenTurns(
            AudioFormat(),
            TextTranscriber(),
            TextSynthesizer(),
            live_thread,
            1,
            recorder=recorder,
        )
        async with asyncio.timeout(3), AsyncExitStack() as resources:
            resources.push_async_callback(live_thread.close)
            resources.push_async_callback(turns.close)
            audio = turns.output_audio()
            request = backend.StartTurn(ActivationKind.WAKE_WORD, room_id="office")
            turn = (await turns.start_turn(request)).turn
            question = AudioFrame(0, "Wie spät ist es?".encode())
            await turns.send_input(turn, question)
            assert await anext(audio) == backend.BackendAudioFrame(
                turn, "Es ist zwölf.".encode()
            )
            assert await anext(audio) == backend.BackendAudioEnd(turn)
            await turns.playback_completed(turn)

        sides = {recording.role: recording for recording in recorder.recordings}
        assert len(recorder.recordings) == len(sides) == 2
        heard, said = sides[RecordingRole.USER], sides[RecordingRole.ASSISTANT]
        assert (heard.role, heard.pcm, heard.text) == (
            RecordingRole.USER,
            "Wie spät ist es?".encode(),
            "Wie spät ist es?",
        )
        assert (said.role, said.pcm, said.text) == (
            RecordingRole.ASSISTANT,
            "Es ist zwölf.".encode(),
            "Es ist zwölf.",
        )
        assert heard.turn_id == said.turn_id == turn.id
        assert heard.conversation == said.conversation
        assert heard.room_id == said.room_id == "office"
        assert not heard.interrupted
        assert not said.interrupted

    asyncio.run(run())


def _command_recognition(
    phrase: str, name: str, outcome: CommandOutcome | Exception, ran: list[str]
):
    """Recognize exactly ``phrase`` as a command that records each run in ``ran``."""

    async def run_command() -> CommandOutcome:
        ran.append(name)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def recognize(transcript: str) -> RecognizedCommand | None:
        if transcript == phrase:
            return RecognizedCommand(name, run_command)
        return None

    return recognize


def test_a_direct_command_replies_without_the_model_and_stays_in_the_thread(
    tmp_path,
) -> None:
    async def run() -> None:
        ran: list[str] = []
        outcome = CommandOutcome("Looked up the local time: 12:00.", "Es ist 12 Uhr.")
        recognize = _command_recognition("Wie spät ist es?", "clock.time", outcome, ran)
        model = ScriptedModel(["Mittag."])
        agent = Agent(model=model)
        store = ThreadStore(tmp_path / "threads.sqlite3")
        async with asyncio.timeout(5), store, AsyncExitStack() as resources:
            live_thread = LiveThread(agent, store)
            resources.push_async_callback(live_thread.close)
            turns = SpokenTurns(
                AudioFormat(),
                TextTranscriber(),
                TextSynthesizer(),
                live_thread,
                1,
                recognize_command=recognize,
            )
            resources.push_async_callback(turns.close)
            audio = turns.output_audio()
            updates = turns.events()
            request = backend.StartTurn(ActivationKind.MANUAL)
            turn = (await turns.start_turn(request)).turn
            await turns.send_input(turn, AudioFrame(0, "Wie spät ist es?".encode()))
            assert await anext(audio) == backend.BackendAudioFrame(
                turn, b"Es ist 12 Uhr."
            )
            assert await anext(audio) == backend.BackendAudioEnd(turn)
            assert ran == ["clock.time"]
            assert model.requests == []

            # The user asked for one thing, so no follow-up turn listens on.
            await turns.playback_completed(turn)
            lifecycle = []
            async for event in updates:
                lifecycle.append(event)
                if isinstance(event, backend.ConversationEnded):
                    break
            assert lifecycle[-2:] == [
                backend.TurnCompleted(turn),
                backend.ConversationEnded("completed"),
            ]

            later = (await turns.start_turn(request)).turn
            await turns.send_input(later, AudioFrame(1, b"Wie bitte?"))
            assert await anext(audio) == backend.BackendAudioFrame(later, b"Mittag.")
            said, done, asked = user_texts(model.requests[-1])
            assert said == "Wie spät ist es?"
            assert "Looked up the local time: 12:00." in done
            assert "Es ist 12 Uhr." in done
            assert asked == "Wie bitte?"

    asyncio.run(run())


def test_a_silent_command_ends_its_turn_without_opening_the_output() -> None:
    async def run() -> None:
        ran: list[str] = []
        outcome = CommandOutcome("Skipped to the next track on wohnzimmer.")
        recognize = _command_recognition("Nächster Song", "music.next", outcome, ran)
        model = ScriptedModel([])
        live_thread = LiveThread(Agent(model=model))
        turns = SpokenTurns(
            AudioFormat(),
            TextTranscriber(),
            TextSynthesizer(),
            live_thread,
            1,
            recognize_command=recognize,
        )
        async with asyncio.timeout(5), AsyncExitStack() as resources:
            resources.push_async_callback(live_thread.close)
            resources.push_async_callback(turns.close)
            updates = turns.events()
            request = backend.StartTurn(ActivationKind.WAKE_WORD)
            turn = (await turns.start_turn(request)).turn
            await turns.send_input(turn, AudioFrame(0, "Nächster Song".encode()))
            lifecycle = []
            async for event in updates:
                lifecycle.append(event)
                if isinstance(event, backend.ConversationEnded):
                    break

            assert ran == ["music.next"]
            assert lifecycle == [
                backend.ConversationStarted(),
                backend.InputSpeechStarted(turn),
                backend.TranscriptCompleted(turn, None),
                backend.TurnCompleted(turn),
                backend.ConversationEnded("completed"),
            ]
            assert model.requests == []

    asyncio.run(run())


def test_the_model_takes_over_a_command_that_fails_and_learns_of_the_attempt() -> None:
    async def run() -> None:
        ran: list[str] = []
        unreachable = ConnectionError("speaker unreachable")
        recognize = _command_recognition("Lauter", "volume.change", unreachable, ran)
        model = ScriptedModel(["Der Lautsprecher antwortet nicht."])
        live_thread = LiveThread(Agent(model=model))
        turns = SpokenTurns(
            AudioFormat(),
            TextTranscriber(),
            TextSynthesizer(),
            live_thread,
            1,
            recognize_command=recognize,
        )
        async with asyncio.timeout(5), AsyncExitStack() as resources:
            resources.push_async_callback(live_thread.close)
            resources.push_async_callback(turns.close)
            audio = turns.output_audio()
            request = backend.StartTurn(ActivationKind.MANUAL)
            turn = (await turns.start_turn(request)).turn
            await turns.send_input(turn, AudioFrame(0, b"Lauter"))
            assert await anext(audio) == backend.BackendAudioFrame(
                turn, b"Der Lautsprecher antwortet nicht."
            )
            assert ran == ["volume.change"]
            (answered,) = model.requests
            texts = user_texts(answered)
            assert "Lauter" in texts
            notices = [text for text in texts if "direct command" in text]
            assert len(notices) == 1
            assert "volume.change" in notices[0]
            assert "speaker unreachable" in notices[0]

    asyncio.run(run())


@pytest.mark.parametrize(
    ("final", "ran", "spoken", "model_requests"),
    [
        ("Lauter", ["volume.change"], b"Okay.", 0),
        # The user went on, so what sounded like a command never was one.
        ("Lauter war es gestern", [], b"Stimmt.", 1),
    ],
)
def test_a_command_heard_early_runs_only_once_the_user_has_finished(
    final: str, ran: list[str], spoken: bytes, model_requests: int
) -> None:
    async def run() -> None:
        carried_out: list[str] = []
        outcome = CommandOutcome("Changed the volume from 40 to 50 percent.", "Okay.")
        recognize = _command_recognition(
            "Lauter", "volume.change", outcome, carried_out
        )
        model = ScriptedModel(["Stimmt."])
        live_thread = LiveThread(Agent(model=model))
        recognition = _ScriptedRecognition()
        turns = SpokenTurns(
            AudioFormat(),
            recognition,
            TextSynthesizer(),
            live_thread,
            5,
            recognize_command=recognize,
            early_response=EarlyResponse.SPECULATE,
        )
        async with asyncio.timeout(5), AsyncExitStack() as resources:
            resources.push_async_callback(live_thread.close)
            resources.push_async_callback(turns.close)
            audio = turns.output_audio()
            request = backend.StartTurn(ActivationKind.MANUAL)
            turn = (await turns.start_turn(request)).turn
            recognition.events.put_nowait(SpeechDetected())
            recognition.events.put_nowait(LikelyTranscript("Lauter"))
            await asyncio.sleep(0.05)
            # Neither the command nor a speculative answer ran ahead of the user.
            assert carried_out == []
            assert model.requests == []

            if final != "Lauter":
                recognition.events.put_nowait(SpeechResumed())
            recognition.events.put_nowait(FinalTranscript(final))
            heard = bytearray()
            async for chunk in audio:
                if isinstance(chunk, backend.BackendAudioEnd):
                    break
                assert chunk.turn == turn
                heard.extend(chunk.pcm)

            assert heard == spoken
            assert carried_out == ran
            assert len(model.requests) == model_requests

    asyncio.run(run())
