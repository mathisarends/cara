import asyncio
from pathlib import Path
from typing import Self
from uuid import UUID

import av
import numpy as np
import pytest
from doubles import (
    CHUNK,
    EndInput,
    FakeVoiceBackend,
    Interrupt,
    ManualActivationSource,
    ManualBargeIn,
    PlaybackCompleted,
    RecordingAudioOutput,
    RecordingObserver,
    StreamingAudioInput,
    settle,
)
from harnessed.kernel import Scope

from cara.agent import PromptActivation
from cara.audio import BufferedAudioInput, Ducking
from cara.voice import (
    ActivationKind,
    CollectVoiceInputs,
    ListenActivation,
    WakeWordDetection,
)
from cara.voice.backend import (
    BackendAudioEnd,
    BackendAudioFrame,
    BackendStreamEndedError,
    ConversationEnded,
    InputSpeechStarted,
    InputTimeoutWarning,
    SessionClosed,
    StartTurn,
    TranscriptCompleted,
    TurnCompleted,
    TurnDiscarded,
    TurnRef,
    TurnStarted,
)
from cara.voice.barge_in import InterruptOnWakeWord
from cara.voice.lifecycle import VoiceLifecycleEvent, VoiceTurnFailed
from cara.voice.loop import VoiceRuntime, ducking, playback
from cara.voice.recording import ConversationRecording

_SPOKEN = b"\x00\x18" * 4800


class _Harness:
    def __init__(
        self,
        *,
        barge_in: ManualBargeIn | None = None,
        interrupt_on_wake_word: bool = False,
    ) -> None:
        self.backend = FakeVoiceBackend()
        self.microphone = StreamingAudioInput()
        self.output = RecordingAudioOutput()
        self.activations = ManualActivationSource()
        self._wake_word_interrupt = interrupt_on_wake_word
        self.observer = RecordingObserver()
        self.scope = Scope()
        self.scope.on(VoiceLifecycleEvent, self.observer.on_lifecycle_event)

        def register(event: CollectVoiceInputs) -> None:
            event.activations.append(self.activations)
            if barge_in is not None:
                event.interruptions.append(barge_in.signals)

        self.scope.on(CollectVoiceInputs, register)
        self.runtime = VoiceRuntime(
            backend=self.backend,
            audio_input=BufferedAudioInput(self.microphone),
            audio_output=self.output,
            scope=self.scope.plugin_scope,
            speech_prebuffer_seconds=0.0,
        )
        self._run: asyncio.Task[None] | None = None
        self._awaited = False

    async def __aenter__(self) -> Self:
        if self._wake_word_interrupt:
            plugin = InterruptOnWakeWord()
            await self.scope.plugin(plugin)
        self._run = asyncio.create_task(self.runtime.run())
        await settle()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.runtime.stop()
        if not self._awaited:
            await self.finished()
        await self.scope.aclose()

    async def finished(self) -> None:
        assert self._run is not None
        self._awaited = True
        await asyncio.wait_for(self._run, timeout=1)

    def capture(self, chunks: int) -> None:
        for _ in range(chunks):
            self.microphone.emit(CHUNK)

    async def activate(self, sequence: int) -> TurnRef:
        self.activations.activate(
            ListenActivation(sequence=sequence, kind=ActivationKind.WAKE_WORD)
        )
        await settle()
        return self.backend.started_turns[-1]

    async def respond(self, turn: TurnRef) -> None:
        self.backend.emit(TranscriptCompleted(turn))
        await settle()
        self.backend.emit_audio(BackendAudioFrame(turn, CHUNK))
        await settle()


async def test_runs_a_turn_from_activation_to_playback_acknowledgement() -> None:
    async with _Harness() as harness:
        harness.capture(3)
        await settle()
        turn = await harness.activate(sequence=2)

        assert harness.backend.start_requests == [
            StartTurn(activation=ActivationKind.WAKE_WORD, pre_roll_sequence=2)
        ]
        assert [sequence for _, sequence in harness.backend.inputs] == [1, 2]

        harness.backend.emit(TurnStarted(turn))
        harness.backend.emit(InputSpeechStarted(turn))
        harness.backend.emit(InputSpeechStarted(turn))
        await harness.respond(turn)
        harness.backend.emit_audio(BackendAudioEnd(turn))
        await settle()

        assert harness.output.chunks == [CHUNK]
        assert harness.backend.commands == [PlaybackCompleted(turn)]

        harness.backend.emit(TurnCompleted(turn))
        await settle()

    assert harness.observer.names == [
        "SessionStarted",
        "UserTurnStarted",
        "UserSpeechStarted",
        "UserSpeechEnded",
        "AssistantTurnStarted",
        "AssistantSpeechStarted",
        "AssistantSpeechCompleted",
        "VoiceTurnEnded",
        "SessionStopped",
    ]


async def test_recording_keeps_wake_word_reply_and_follow_up_in_one_mp3(tmp_path):
    async with _Harness() as harness:
        await harness.scope.plugin(ConversationRecording(tmp_path))
        harness.microphone.emit(_tone(1600, 16_000))
        harness.capture(15)
        harness.microphone.emit(_tone(400, 16_000))
        harness.capture(3)
        await settle()
        turn = await harness.activate(sequence=19)
        harness.backend.emit(TranscriptCompleted(turn))
        await settle()
        reply = _tone(800, 24_000)
        harness.backend.emit_audio(BackendAudioFrame(turn, reply))
        harness.backend.emit_audio(BackendAudioEnd(turn))
        await settle()
        harness.backend.emit(TurnCompleted(turn))
        follow_up = TurnRef(UUID(int=1))
        harness.backend.emit(TurnStarted(follow_up))
        await settle()
        harness.microphone.emit(_tone(1200, 16_000))
        await settle()
        harness.backend.emit(TurnDiscarded(follow_up))
        harness.backend.emit(ConversationEnded("inactivity"))
        await settle()
        harness.microphone.emit(_tone(1600, 16_000))
        await settle()

    assert _recorded_tones(tmp_path) == [400, 800, 1200]


async def test_recording_cuts_unplayed_speech_and_keeps_the_interruption(
    tmp_path, monkeypatch, clock
):
    monkeypatch.setattr(playback, "monotonic", clock)
    barge_in = ManualBargeIn()
    async with _Harness(barge_in=barge_in) as harness:
        await harness.scope.plugin(ConversationRecording(tmp_path))
        harness.microphone.emit(_tone(400, 16_000))
        await settle()
        turn = await harness.activate(sequence=0)
        harness.backend.emit(TranscriptCompleted(turn))
        await settle()
        reply = _tone(800, 24_000) + _tone(1600, 24_000)
        harness.backend.emit_audio(BackendAudioFrame(turn, reply))
        await settle()
        clock.now += 0.08
        harness.microphone.emit(_tone(1200, 16_000))
        await settle()
        barge_in.signal(sequence=1)
        await settle()

    assert _recorded_tones(tmp_path) == [400, 800, 1200]


async def test_prompt_and_ignored_wake_word_never_start_a_recording(tmp_path):
    async with _Harness() as harness:
        await harness.scope.plugin(ConversationRecording(tmp_path))
        harness.activations.activate(PromptActivation("Dinner is ready."))
        await settle()
        turn = harness.backend.started_turns[-1]
        harness.backend.emit_audio(BackendAudioFrame(turn, _SPOKEN))
        await settle()
        await harness.activate(sequence=0)
        harness.backend.emit_audio(BackendAudioEnd(turn))
        await settle()

    assert not list(tmp_path.iterdir())


async def test_unwritable_recording_does_not_stop_the_conversation(tmp_path, caplog):
    blocked = tmp_path / "blocked"
    blocked.touch()
    async with _Harness() as harness:
        await harness.scope.plugin(ConversationRecording(blocked))
        harness.capture(2)
        await settle()
        turn = await harness.activate(sequence=1)
        await harness.respond(turn)
        harness.backend.emit_audio(BackendAudioEnd(turn))
        await settle()

    assert PlaybackCompleted(turn) in harness.backend.commands
    assert "Could not save conversation" in caplog.text


def _tone(frequency: int, rate: int) -> bytes:
    times = np.arange(round(rate * 0.08)) / rate
    return (12000 * np.sin(2 * np.pi * frequency * times)).astype("<i2").tobytes()


def _recorded_tones(directory: Path) -> list[int]:
    (path,) = directory.glob("*.mp3")
    with av.open(path, "r") as audio:
        assert audio.format.name == "mp3"
        samples = np.concatenate([f.to_ndarray()[0] for f in audio.decode(audio=0)])
    result: list[int] = []
    for offset in range(0, len(samples) - 480, 480):
        window = samples[offset : offset + 480]
        if np.mean(window**2) < 0.04:
            continue
        peak = int(np.argmax(np.abs(np.fft.rfft(window)))) * 50
        if not result or peak != result[-1]:
            result.append(peak)
    return result


async def test_only_the_silent_active_turn_gets_a_timeout_warning() -> None:
    async with _Harness() as harness:
        turn = await harness.activate(sequence=0)
        now = asyncio.get_running_loop().time()
        harness.backend.emit(InputTimeoutWarning(turn, now - 1))
        harness.backend.emit(InputTimeoutWarning(TurnRef(UUID(int=81)), now + 2))
        await settle()
        assert "ListeningTimeoutWarning" not in harness.observer.names
        harness.backend.emit(InputTimeoutWarning(turn, now + 2))
        await settle()
        assert harness.observer.names[-1] == "ListeningTimeoutWarning"
        harness.backend.emit(InputSpeechStarted(turn))
        harness.backend.emit(InputTimeoutWarning(turn, now + 2))
        await settle()
        assert harness.observer.names[-1] == "UserSpeechStarted"


async def test_a_turn_the_backend_completes_without_audio_never_opens_the_output() -> (
    None
):
    async with _Harness() as harness:
        turn = await harness.activate(sequence=0)
        harness.backend.emit(TranscriptCompleted(turn))
        harness.backend.emit(TurnCompleted(turn))
        await settle()

        assert harness.output.start_formats == []
        assert harness.backend.commands == []
        await harness.activate(sequence=1)
        assert len(harness.backend.start_requests) == 2

    assert harness.observer.names[:5] == [
        "SessionStarted",
        "UserTurnStarted",
        "UserSpeechStarted",
        "UserSpeechEnded",
        "AssistantTurnStarted",
    ]
    assert "AssistantSpeechStarted" not in harness.observer.names
    assert harness.observer.names[5] == "VoiceTurnEnded"


async def test_rejects_an_activation_while_a_turn_is_active(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level("INFO", logger="cara.voice.loop.runtime"):
        async with _Harness() as harness:
            harness.capture(1)
            await settle()
            await harness.activate(sequence=0)
            harness.activations.activate(
                ListenActivation(
                    sequence=0,
                    kind=ActivationKind.WAKE_WORD,
                    detection=WakeWordDetection(sequence=0, score=0.9, name="jarvis"),
                )
            )
            await settle()

            assert len(harness.backend.start_requests) == 1
            assert "WakeWordDetected" in harness.observer.names

    assert "Ignoring the wake_word activation" in caplog.text


async def test_a_prompted_turn_waits_until_the_backend_is_free() -> None:
    async with _Harness() as harness:
        turn = await harness.activate(sequence=0)
        harness.activations.activate(PromptActivation("Remind them of the tea."))
        await settle()
        assert harness.backend.assistant_prompts == []

        await harness.respond(turn)
        harness.backend.emit_audio(BackendAudioEnd(turn))
        await settle()
        harness.backend.listens_for_follow_up = True
        harness.backend.emit(TurnCompleted(turn))
        await settle()
        assert harness.backend.assistant_prompts == []

        harness.backend.listens_for_follow_up = False
        harness.backend.emit(ConversationEnded("inactivity"))
        await settle()
        assert harness.backend.assistant_prompts == ["Remind them of the tea."]

        prompted = harness.backend.started_turns[-1]
        harness.backend.emit_audio(BackendAudioFrame(prompted, CHUNK))
        await settle()

    assert harness.output.chunks == [CHUNK, CHUNK]
    assert harness.observer.names[-5:] == [
        "VoiceConversationEnded",
        "AssistantTurnStarted",
        "AssistantSpeechStarted",
        "VoiceTurnEnded",
        "SessionStopped",
    ]


async def test_shutdown_declines_a_queued_room_announcement() -> None:
    delivery = asyncio.get_running_loop().create_future()
    async with _Harness() as harness:
        await harness.activate(sequence=0)
        announcement = PromptActivation(
            "Dinner is ready.", room_id="kitchen", delivery=delivery
        )
        harness.activations.activate(announcement)
        await settle()
        assert not delivery.done()

    assert delivery.result() is False


async def test_barge_in_is_ignored_while_the_user_holds_the_floor() -> None:
    barge_in = ManualBargeIn()
    async with _Harness(barge_in=barge_in) as harness:
        await harness.activate(sequence=0)
        barge_in.signal(sequence=0)
        await settle()

        assert harness.backend.commands == []
        assert "VoiceTurnInterrupted" not in harness.observer.names


async def test_barge_in_interrupts_the_response_and_starts_a_new_turn() -> None:
    barge_in = ManualBargeIn()
    async with _Harness(barge_in=barge_in) as harness:
        turn = await harness.activate(sequence=0)
        assert harness.output.ducked
        await harness.respond(turn)
        assert harness.output.ducked

        barge_in.signal(sequence=7)
        await settle()

        assert harness.backend.commands == [Interrupt(turn, 7)]
        assert harness.backend.start_requests[-1] == StartTurn(
            activation=ActivationKind.BARGE_IN, pre_roll_sequence=7
        )
        assert harness.output.clear_calls >= 1
        names = harness.observer.names
        assert names.index("VoiceTurnInterrupted") < names.index("VoiceTurnEnded")
        assert names.count("UserTurnStarted") == 2
        assert harness.output.ducked

    assert not harness.output.ducked


async def test_a_follow_up_keeps_music_down_until_the_microphone_closes() -> None:
    async with _Harness() as harness:
        turn = await harness.activate(sequence=0)
        await harness.respond(turn)
        harness.backend.emit(TurnCompleted(turn))
        follow_up = TurnRef(UUID(int=1))
        harness.backend.emit(TurnStarted(follow_up))
        await settle()
        assert harness.output.levels == [Ducking.SPEECH]

        harness.backend.emit(InputSpeechStarted(follow_up))
        await settle()
        assert harness.output.ducked

        harness.backend.emit(TurnDiscarded(follow_up))
        await settle()
        assert harness.output.levels == [Ducking.SPEECH, Ducking.OFF]


async def test_thinking_lifts_music_until_audio_and_neither_phase_uploads_room_sound(
    monkeypatch,
) -> None:
    monkeypatch.setattr(ducking, "_THINKING_DELAY_SECONDS", 0.0)
    async with _Harness() as harness:
        turn = await harness.activate(sequence=0)
        harness.backend.emit(TranscriptCompleted(turn))
        await settle()
        harness.capture(2)
        await settle()
        assert harness.output.levels == [Ducking.SPEECH, Ducking.THINKING]
        harness.backend.emit_audio(BackendAudioFrame(turn, CHUNK))
        await settle()
        assert harness.output.levels[-1] is Ducking.THINKING
        harness.backend.emit_audio(BackendAudioFrame(turn, _SPOKEN))
        await settle()
        harness.capture(2)
        await settle()
        assert harness.output.ducked
        assert harness.backend.inputs == []
    assert harness.output.levels[-1] is Ducking.OFF


async def test_sonos_background_alone_never_reaches_recognition() -> None:
    async with _Harness() as harness:
        harness.output.music = True
        harness.capture(4)
        await settle()
        turn = await harness.activate(sequence=3)
        harness.capture(10)
        await settle()
        assert harness.output.ducked
        assert harness.backend.inputs == []
        harness.backend.emit(TurnDiscarded(turn))
        await settle()
        assert not harness.output.ducked


async def test_long_gap_after_an_acknowledgement_lifts_music_then_ducks_again(
    monkeypatch,
) -> None:
    monkeypatch.setattr(ducking, "_THINKING_DELAY_SECONDS", 0.0)
    async with _Harness() as harness:
        turn = await harness.activate(sequence=0)
        harness.backend.emit(TranscriptCompleted(turn))
        await settle()
        harness.backend.emit_audio(BackendAudioFrame(turn, _SPOKEN))
        await settle()
        assert harness.output.ducked
        async with asyncio.timeout(2):
            while harness.output.ducked:
                await asyncio.sleep(0)
        assert harness.output.levels[-1] is Ducking.THINKING
        harness.backend.emit_audio(BackendAudioFrame(turn, _SPOKEN))
        await settle()
        assert harness.output.ducked


async def test_wake_word_barge_in_interrupts_through_the_activation() -> None:
    async with _Harness(interrupt_on_wake_word=True) as harness:
        turn = await harness.activate(sequence=0)
        await harness.respond(turn)

        await harness.activate(sequence=4)

        assert harness.backend.commands == [Interrupt(turn, 4)]
        assert harness.backend.start_requests[-1] == StartTurn(
            activation=ActivationKind.BARGE_IN, pre_roll_sequence=4
        )


async def test_music_requires_a_wake_word_to_interrupt_even_in_speech_mode() -> None:
    barge_in = ManualBargeIn()
    async with _Harness(barge_in=barge_in) as harness:
        harness.output.music = True
        turn = await harness.activate(sequence=0)
        harness.backend.emit(TranscriptCompleted(turn))
        await settle()
        barge_in.signal(sequence=1)
        await settle()
        harness.backend.emit_audio(BackendAudioFrame(turn, CHUNK))
        await settle()
        barge_in.signal(sequence=2)
        await settle()
        assert harness.backend.commands == []
        await harness.activate(sequence=3)
        assert harness.backend.commands == [Interrupt(turn, 3)]


async def test_an_activation_timeout_ends_the_turn_input() -> None:
    async with _Harness() as harness:
        harness.activations.activate(
            ListenActivation(speech_start_timeout_seconds=0.01)
        )
        async with asyncio.timeout(1):
            while not harness.backend.commands:
                await asyncio.sleep(0)
        await settle()
        turn = harness.backend.started_turns[0]

        assert harness.backend.commands == [EndInput(turn, 0)]
        assert not harness.output.ducked


async def test_a_failed_upload_fails_and_ends_the_turn() -> None:
    async with _Harness() as harness:
        harness.backend.input_error = ConnectionError("upload lost")
        turn = await harness.activate(sequence=0)
        harness.capture(1)
        await settle()

        assert harness.backend.commands == [Interrupt(turn, None)]
        failure = next(
            event
            for event in harness.observer.events
            if isinstance(event, VoiceTurnFailed)
        )
        assert failure.message == "upload lost"
        assert harness.observer.names[-1] == "VoiceTurnEnded"


async def test_a_backend_failure_releases_the_turn_and_raises() -> None:
    async with _Harness() as harness:
        turn = await harness.activate(sequence=0)
        harness.backend.emit(ConnectionError("gateway gone"))
        with pytest.raises(ConnectionError, match="gateway gone"):
            await harness.finished()

    assert harness.backend.commands == [Interrupt(turn, None)]
    assert harness.observer.names[-3:] == [
        "VoiceTurnFailed",
        "VoiceTurnEnded",
        "SessionStopped",
    ]
    assert harness.microphone.stop_calls == 1
    assert harness.output.stop_calls == 1
    assert _leftover_tasks() == set()


async def test_a_capture_failure_raises_from_run() -> None:
    async with _Harness() as harness:
        harness.microphone.emit(OSError("microphone unplugged"))
        with pytest.raises(OSError, match="microphone unplugged"):
            await harness.finished()

    assert _leftover_tasks() == set()


async def test_an_ended_event_stream_is_an_error() -> None:
    async with _Harness() as harness:
        harness.backend.emit(None)
        with pytest.raises(BackendStreamEndedError):
            await harness.finished()


async def test_a_closed_backend_session_ends_the_run_normally() -> None:
    async with _Harness() as harness:
        harness.backend.emit(SessionClosed(reason="replaced"))
        await harness.finished()

    assert harness.observer.names == ["SessionStarted", "SessionStopped"]


async def test_stop_is_idempotent_and_run_only_runs_once() -> None:
    async with _Harness() as harness:
        pass
    await harness.runtime.stop()

    with pytest.raises(RuntimeError):
        await harness.runtime.run()
    assert harness.microphone.stop_calls == 1


def _leftover_tasks() -> set[asyncio.Task[object]]:
    return asyncio.all_tasks() - {asyncio.current_task()}
