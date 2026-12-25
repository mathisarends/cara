import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Mapping, Sequence
from contextlib import AsyncExitStack, aclosing

import pytest
from doubles import (
    Calculator,
    MemoryRecorder,
    TextSynthesizer,
    TextTranscriber,
    settle,
    user_texts,
)
from harnessed import Agent, Plugin, hook, tool
from harnessed.events import InboxAddedEvent, TextDeltaEvent, TurnEndedEvent
from harnessed.kernel import Scope
from harnessed.models import (
    InputOrigin,
    ModelChunk,
    ModelRequest,
    ModelResponse,
    ToolMessage,
    UserMessage,
)
from harnessed.sessions.hooks import SessionAppended
from harnessed.testing import CallbackModel, ScriptedModel, call

from cara import LiveThread, ThreadState
from cara.audio import AudioFormat, AudioFrame
from cara.extensions.acknowledgements import SpokenAcknowledgements
from cara.situation import VoiceOrigin
from cara.speech import (
    FinalTranscript,
    LikelyTranscript,
    RecognitionEvent,
    SpeechDetected,
    SpeechResumed,
)
from cara.voice import (
    ACKNOWLEDGE,
    ActivationKind,
    CommandCatalog,
    EarlyResponse,
    RecordingRole,
    VoiceCommand,
    spoken as backend,
)
from cara.voice.spoken import SpokenTurns, TurnRecognition

_SPOKEN_CHARACTERS_PER_SECOND = 32_000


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

    @tool(description="Find trains to Hamburg.", readonly=True)
    async def connections(self) -> str:
        self._started.set()
        await self._release.wait()
        return "08:00 direct, 09:00 with transfer"

    @hook(SessionAppended)
    async def _turn_finished(self, event: SessionAppended) -> None:
        if isinstance(event.event, TurnEndedEvent):
            self._finished.set()
            if self._hold_result:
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
        feedback = _Confirmations(confirmations, stalls=committed_before_barge_in)
        feedback_model = CallbackModel(feedback.stream)
        acknowledgements = SpokenAcknowledgements(
            feedback_model, steering_only=steering_only
        )
        async with asyncio.timeout(5), Scope() as scope, AsyncExitStack() as resources:
            await scope.install([acknowledgements], strict=True)
            turns = SpokenTurns(
                TurnRecognition(recognizer, fmt, 1),
                synthesizer,
                live_thread,
                acknowledge=scope.get(ACKNOWLEDGE),
            )
            resources.push_async_callback(turns.close)
            audio = turns.output_audio()
            turn = await _say(turns, "Find trains to Hamburg.")
            await started.wait()
            corrections = ["Direct only."]
            if committed_before_barge_in:
                release.set()
                await finished.wait()
                assert await anext(audio) == backend.BackendAudioFrame(
                    turn, b"Two trains available."
                )
            else:
                corrections.append("Before noon.")
            for sequence, correction in enumerate(corrections, start=1):
                await turns.interrupt(turn, backend.Interruption(sequence, 0.0))
                turn = await _say(
                    turns, correction, sequence, kind=ActivationKind.BARGE_IN
                )
                if not committed_before_barge_in:
                    expected = (confirmations[correction] + " ").encode()
                    assert await anext(audio) == backend.BackendAudioFrame(
                        turn, expected
                    )
            release.set()
            assert await _spoken_audio(audio, turn) == b"08:00 direct."
            if committed_before_barge_in:
                await feedback.cancelled.wait()
            feedback_inputs = [r.messages[-1].text for r in feedback_model.requests]
            assert feedback_inputs == (
                corrections
                if steering_only
                else ["Find trains to Hamburg.", *corrections]
            )
            _check_correction_requests(
                feedback_model.requests[-len(corrections) :],
                provider_options=(
                    {} if steering_only else {"openai_reasoning_effort": "none"}
                ),
            )
            assert len(model.requests) == (3 if committed_before_barge_in else 2)
            messages = [message.text for message in model.requests[-1].messages]
            instructions = [
                message.text
                for message in model.requests[-1].messages
                if isinstance(message, UserMessage)
                and message.origin is InputOrigin.USER
            ]
            assert instructions == ["Find trains to Hamburg.", *corrections]
            assert "08:00 direct, 09:00 with transfer" in messages

    asyncio.run(run())


async def _say(
    turns: SpokenTurns,
    text: str,
    sequence: int = 0,
    *,
    kind: ActivationKind = ActivationKind.MANUAL,
) -> backend.TurnRef:
    request = backend.StartTurn(kind)
    started = await turns.start_turn(request)
    frame = AudioFrame(sequence, text.encode())
    await turns.send_input(started.turn, frame)
    return started.turn


class _Confirmations:
    def __init__(self, confirmations: Mapping[str, str], *, stalls: bool) -> None:
        self.cancelled = asyncio.Event()
        self._confirmations = confirmations
        self._stalls = stalls

    async def stream(self, request: ModelRequest) -> AsyncGenerator[ModelChunk]:
        confirmation = self._confirmations.get(request.messages[-1].text)
        if confirmation is None:
            yield ModelChunk(text="SKIP")
            return
        if self._stalls:
            try:
                await asyncio.Future()
            finally:
                self.cancelled.set()
        yield ModelChunk(text=confirmation)


async def _spoken_audio(
    audio: AsyncIterator[backend.BackendAudio], turn: backend.TurnRef
) -> bytes:
    spoken = bytearray()
    async for chunk in audio:
        assert chunk.turn == turn
        if isinstance(chunk, backend.BackendAudioEnd):
            break
        spoken.extend(chunk.pcm)
    return bytes(spoken)


def _check_correction_requests(
    requests: Sequence[ModelRequest], *, provider_options: Mapping[str, str]
) -> None:
    for request in requests:
        assert len(request.messages) == 2
        assert "changed detail" in request.messages[0].text
        assert not request.tools
        assert request.settings.provider_options == provider_options


class _ScriptedRecognition:
    def __init__(self) -> None:
        self.events: asyncio.Queue[RecognitionEvent] = asyncio.Queue()

    async def recognize(
        self,
        audio: AsyncIterator[bytes],
        *,
        previous_reply: str | None = None,
        keyterms: tuple[str, ...] = (),
    ) -> AsyncGenerator[RecognitionEvent]:
        while True:
            event = await self.events.get()
            yield event
            if isinstance(event, FinalTranscript):
                return


@pytest.mark.parametrize("failed", [False, True])
def test_direct_command_runs_once_and_is_remembered_on_follow_up(failed: bool):
    async def run():
        executed = []
        acknowledgements = []
        heard = []

        async def execute():
            executed.append("office")
            if failed:
                raise TimeoutError

        async def commands_for(room_id):
            assert room_id == "office"
            commands = CommandCatalog()
            command = VoiceCommand("switch off office lights", execute)
            commands.add(("Licht aus",), command)
            return commands

        async def acknowledge(transcript: str, *, steering: bool = False) -> None:
            acknowledgements.append(transcript)

        model = ScriptedModel(["Im Arbeitszimmer."])
        agent = Agent(model=model)
        thread = LiveThread(agent)
        recognition = _ScriptedRecognition()
        synthesizer = TextSynthesizer()
        audio_format = AudioFormat()
        turns = SpokenTurns(
            TurnRecognition(recognition, audio_format, 1, commands_for=commands_for),
            synthesizer,
            thread,
            acknowledge=acknowledge,
            early_response=EarlyResponse.SPECULATE,
            on_speech=heard.append,
        )
        async with asyncio.timeout(4), AsyncExitStack() as resources:
            resources.push_async_callback(turns.close)
            audio = turns.output_audio()
            request = backend.StartTurn(ActivationKind.MANUAL, room_id="office")
            turn = (await turns.start_turn(request)).turn
            recognition.events.put_nowait(LikelyTranscript("Licht aus."))
            recognition.events.put_nowait(FinalTranscript("Licht aus."))
            if failed:
                failure = await anext(audio)
                assert isinstance(failure, backend.BackendAudioFrame)
                assert "nicht bestätigen" in failure.pcm.decode()
            assert await anext(audio) == backend.BackendAudioEnd(turn)
            assert executed == ["office"]
            assert model.requests == []
            assert acknowledgements == []
            assert heard == [VoiceOrigin("office")]

            await turns.playback_completed(turn)
            recognition.events.put_nowait(FinalTranscript("In welchem Raum?"))
            answer = await anext(audio)
            assert isinstance(answer, backend.BackendAudioFrame)
            assert answer.pcm == b"Im Arbeitszimmer."
            (follow_up,) = model.requests
            context = [message.text for message in follow_up.messages]
            assert "Licht aus." in context
            expected = "Could not confirm execution of" if failed else "Completed"
            assert any(
                f"{expected} switch off office lights" in text for text in context
            )
            assert executed == ["office"]

    asyncio.run(run())


def test_revised_command_never_runs_the_tentative_action():
    async def run():
        actions = []

        async def switch():
            actions.append("on")

        async def commands_for(room_id):
            catalog = CommandCatalog()
            command = VoiceCommand("lights on", switch)
            catalog.add(("Licht an",), command)
            return catalog

        model = ScriptedModel(["Okay."])
        agent = Agent(model=model)
        thread = LiveThread(agent)
        recognition = _ScriptedRecognition()
        synthesizer = TextSynthesizer()
        audio_format = AudioFormat()
        turns = SpokenTurns(
            TurnRecognition(recognition, audio_format, 1, commands_for=commands_for),
            synthesizer,
            thread,
            early_response=EarlyResponse.SPECULATE,
        )
        async with asyncio.timeout(4), AsyncExitStack() as resources:
            resources.push_async_callback(turns.close)
            request = backend.StartTurn(ActivationKind.MANUAL)
            await turns.start_turn(request)
            recognition.events.put_nowait(LikelyTranscript("Licht an"))
            await settle()
            recognition.events.put_nowait(SpeechResumed())
            recognition.events.put_nowait(FinalTranscript("Licht an, aber erst morgen"))
            audio = turns.output_audio()
            assert isinstance(await anext(audio), backend.BackendAudioFrame)
            assert actions == []
            assert len(model.requests) == 1
            assert "Licht an, aber erst morgen" in user_texts(model.requests[0])

    asyncio.run(run())


class _Lights(Plugin):
    def __init__(self, switched_on: list[str]) -> None:
        super().__init__()
        self._switched_on = switched_on

    @tool(description="Turn on the light in a room.")
    async def turn_on(self, room: str) -> str:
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
                TurnRecognition(recognition, AudioFormat(), 5),
                TextSynthesizer(),
                live_thread,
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
            await settle()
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
            await settle()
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
        question = "Regnet es heute in Köln?"
        preamble = "Ich schau nach dem Regen in Köln."

        failure = ConnectionError("feedback unavailable")
        feedback_text = "SKIP" if outcome == "skip" else preamble + "SKIP"
        answer = _GatedReply("Heute bleibt es trocken.")
        feedback = _GatedReply(
            feedback_text, error=failure if outcome == "error" else None
        )
        main_model = CallbackModel(answer.stream)
        agent = Agent(model=main_model)
        live_thread = LiveThread(agent)
        feedback_model = CallbackModel(feedback.stream)
        plugin = SpokenAcknowledgements(feedback_model)
        async with asyncio.timeout(5), Scope() as scope, AsyncExitStack() as resources:
            await scope.install([plugin], strict=True)
            resources.push_async_callback(live_thread.close)
            audio_format = AudioFormat()
            transcriber = TextTranscriber()
            synthesizer = TextSynthesizer()
            turns = SpokenTurns(
                TurnRecognition(transcriber, audio_format, 1),
                synthesizer,
                live_thread,
                acknowledge=scope.get(ACKNOWLEDGE),
            )
            resources.push_async_callback(turns.close)
            request = backend.StartTurn(ActivationKind.MANUAL)
            turn = (await turns.start_turn(request)).turn
            frame = AudioFrame(0, question.encode())
            await turns.send_input(turn, frame)
            audio = turns.output_audio()
            await asyncio.gather(answer.started.wait(), feedback.started.wait())
            (feedback_request,) = feedback_model.requests
            assert feedback_request.messages[-1].text == question
            assert not feedback_request.tools
            assert feedback_request.settings.provider_options == {
                "openai_reasoning_effort": "none"
            }
            if outcome == "interrupt":
                await turns.interrupt(turn, backend.Interruption(1, 0.0))
                await turns.close()
            else:
                if outcome != "answer":
                    feedback.release.set()
                    await feedback.closed.wait()
                if outcome == "feedback":
                    assert await anext(audio) == backend.BackendAudioFrame(
                        turn, (preamble + " ").encode()
                    )
                answer.release.set()
                assert await anext(audio) == backend.BackendAudioFrame(
                    turn, b"Heute bleibt es trocken."
                )
                assert await anext(audio) == backend.BackendAudioEnd(turn)
            await asyncio.gather(answer.closed.wait(), feedback.closed.wait())

    asyncio.run(run())


class _GatedReply:
    def __init__(self, text: str, *, error: Exception | None = None) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.closed = asyncio.Event()
        self._text = text
        self._error = error

    async def stream(self, _request: ModelRequest) -> AsyncGenerator[ModelChunk]:
        self.started.set()
        try:
            await self.release.wait()
            if self._error is not None:
                raise self._error
            yield ModelChunk(text=self._text)
        finally:
            self.closed.set()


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
                TurnRecognition(transcriber, fmt, 0.25), synthesizer, live_thread
            )
            resources.push_async_callback(voice_backend.close)
            audio = voice_backend.output_audio()
            updates = voice_backend.events()

            started = await _say(voice_backend, "pause")
            assert await anext(audio) == backend.BackendAudioFrame(
                started, b"Sitzung 1. "
            )
            await voice_backend.interrupt(started, backend.Interruption(1, 0.0))
            replacement = await _say(voice_backend, "Hallo", 1)
            assert await anext(audio) == backend.BackendAudioFrame(
                replacement, b"Sitzung 1. "
            )
            assert await anext(audio) == backend.BackendAudioFrame(
                replacement, b"Hallo"
            )
            assert await anext(audio) == backend.BackendAudioEnd(replacement)
            assert cancelled.is_set()

            await voice_backend.playback_completed(replacement)
            follow_up = await _follow_up_turn(updates)
            assert await anext(updates) == backend.TurnDiscarded(follow_up)
            assert await anext(updates) == backend.ConversationEnded("inactivity")
            fresh = await _say(voice_backend, "Hallo", 1)
            assert await anext(audio) == backend.BackendAudioFrame(
                fresh, b"Sitzung 2. "
            )

    async def bounded_run() -> None:
        async with asyncio.timeout(15):
            await run()

    asyncio.run(bounded_run())


async def _follow_up_turn(
    updates: AsyncIterator[backend.BackendEvent],
) -> backend.TurnRef:
    async for event in updates:
        if isinstance(event, backend.TurnStarted):
            return event.turn
    raise AssertionError("No follow-up turn started")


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
        turns = SpokenTurns(
            TurnRecognition(recognizer, fmt, 1), synthesizer, live_thread
        )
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
            played_seconds = len("Five. That is tw") / _SPOKEN_CHARACTERS_PER_SECOND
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
    ("heard", "notice"),
    [
        pytest.param(
            "Ich schau nach. Heu",
            "before hearing any of your reply",
            id="no whole word of the answer",
        ),
        pytest.param(
            "Ich schau nach. Heute bleibt e",
            'only up to "Heute bleibt"',
            id="into the answer",
        ),
    ],
)
def test_a_spoken_acknowledgement_is_not_part_of_the_heard_reply(
    heard: str, notice: str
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
            TurnRecognition(TextTranscriber(), AudioFormat(), 1),
            TextSynthesizer(),
            live_thread,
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

            played_seconds = len(heard) / _SPOKEN_CHARACTERS_PER_SECOND
            barge_in = backend.Interruption(1, played_seconds)
            await turns.interrupt(turn, barge_in)
            interruption = backend.StartTurn(ActivationKind.BARGE_IN)
            follow_up = (await turns.start_turn(interruption)).turn
            await turns.send_input(follow_up, AudioFrame(1, b"Und morgen?"))
            while not isinstance(await anext(audio), backend.BackendAudioEnd):
                pass

            messages = [message.text for message in model.requests[-1].messages]
            assert sum(notice in text for text in messages) == 1

    asyncio.run(run())


def test_the_users_answer_is_recognized_knowing_what_cara_asked() -> None:
    async def run() -> None:
        model = ScriptedModel(["Welchen Künstler?", "Queen läuft."])
        live_thread = LiveThread(Agent(model=model))
        transcriber = TextTranscriber()
        turns = SpokenTurns(
            TurnRecognition(transcriber, AudioFormat(), 1),
            TextSynthesizer(),
            live_thread,
        )
        async with asyncio.timeout(5), AsyncExitStack() as resources:
            resources.push_async_callback(live_thread.close)
            resources.push_async_callback(turns.close)
            audio = turns.output_audio()
            updates = turns.events()
            request = backend.StartTurn(ActivationKind.MANUAL)
            turn = (await turns.start_turn(request)).turn
            await turns.send_input(turn, AudioFrame(0, b"Spiel Musik."))
            while not isinstance(await anext(audio), backend.BackendAudioEnd):
                pass
            await turns.playback_completed(turn)
            follow_up = None
            while follow_up is None:
                update = await anext(updates)
                if isinstance(update, backend.TurnStarted):
                    follow_up = update.turn
            await turns.send_input(follow_up, AudioFrame(1, b"Queen."))
            while not isinstance(await anext(audio), backend.BackendAudioEnd):
                pass

        assert transcriber.previous_replies == [None, "Welchen Künstler?"]

    asyncio.run(run())


def test_an_assistant_turn_answers_the_prompt_then_listens_for_a_reply() -> None:
    async def run() -> None:
        model = ScriptedModel(["Zeit fuer den Tee."])
        agent = Agent(model=model)
        live_thread = LiveThread(agent)
        async with AsyncExitStack() as resources:
            resources.push_async_callback(live_thread.close)
            voice_backend = SpokenTurns(
                TurnRecognition(TextTranscriber(), AudioFormat(), 0.25),
                TextSynthesizer(),
                live_thread,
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
            assert not any(
                isinstance(message, UserMessage) and message.origin is InputOrigin.USER
                for message in request.messages
            )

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
        turns = SpokenTurns(
            TurnRecognition(transcriber, audio_format, 1), synthesizer, live_thread
        )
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
            TurnRecognition(TextTranscriber(), AudioFormat(), 1),
            TextSynthesizer(),
            live_thread,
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
