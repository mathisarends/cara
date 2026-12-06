import asyncio
import contextlib
import logging
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
)
from contextlib import AbstractContextManager, aclosing
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from uuid import uuid4

from harnessed import events as agent_events
from harnessed.events.stream import StreamItem
from harnessed.models import UserMessage
from harnessed.tracing import Span, traced

from cara.agent import LiveThread, StreamedText, ThreadState
from cara.audio import AudioFormat, AudioFrame
from cara.commands import CommandOutcome, CommandRecognition, RecognizedCommand
from cara.situation import VOICE_ORIGIN, VoiceOrigin
from cara.speech import (
    FinalTranscript,
    LikelyTranscript,
    SpeakerMatch,
    SpeakerRecognizer,
    SpeechDetected,
    SpeechRecognition,
    SpeechResumed,
    SpeechSynthesis,
)
from cara.voice.acknowledgement import (
    Acknowledge,
    AcknowledgementOutcome,
    acknowledged_phrases,
)
from cara.voice.activation import ActivationKind
from cara.voice.hooks import SpokenReply, interruption_notice
from cara.voice.recording import (
    RecordedConversation,
    RecordingRole,
    VoiceRecorder,
)
from cara.voice.tracing import (
    record_acknowledgement,
    record_command,
    record_heard,
    record_thread,
    voice_turn_span,
)
from cara.voice.turn_taking import EarlyResponse

from . import models
from .errors import TurnAlreadyActiveError
from .models import TurnRef
from .output import SpokenOutput, elapsed_ms
from .phrases import speakable_phrases
from .port import VoiceBackend
from .timeline import SpeechTimeline
from .turn_recording import TurnRecording

logger = logging.getLogger(__name__)

# A direct command exists to be quick. One that takes longer hangs on its
# device, and the model takes the request over.
_COMMAND_TIMEOUT_SECONDS = 5.0

type NoticeInterruption = Callable[[SpokenReply], Awaitable[UserMessage | None]]


@dataclass(frozen=True, slots=True)
class _RequestOrigin:
    room_id: str | None
    speaker: str | None


@dataclass(frozen=True, slots=True)
class _Reply:
    """What a reply to one transcript needs before its answer can play."""

    transcript: str
    speaker: SpeakerMatch | None
    request_origin: _RequestOrigin
    steering: bool
    acknowledgement: asyncio.Task[str | None] | None
    # A tentative answer, when it was started before the end of the turn.
    answer: AsyncGenerator[StreamItem[None]] | None
    # The direct command the transcript means, which then replaces the answer.
    command: RecognizedCommand | None = None


class SpokenTurns(VoiceBackend):
    def __init__(
        self,
        input_format: AudioFormat,
        transcriber: SpeechRecognition,
        synthesizer: SpeechSynthesis,
        live_thread: LiveThread,
        speech_start_timeout_seconds: float,
        *,
        speaker_recognizer: SpeakerRecognizer | None = None,
        acknowledge: Acknowledge | None = None,
        recognize_command: CommandRecognition | None = None,
        early_response: EarlyResponse = EarlyResponse.OFF,
        recorder: VoiceRecorder | None = None,
        notice_interruption: NoticeInterruption = interruption_notice,
    ) -> None:
        if speaker_recognizer is not None and input_format != AudioFormat():
            raise ValueError("Speaker recognition requires 16 kHz mono PCM16")
        self._speaker_recognizer = speaker_recognizer
        self._acknowledge = acknowledge
        self._recognize_command = recognize_command
        self._early_response = early_response
        self._recorder = recorder
        self._notice_interruption = notice_interruption
        self._conversation: RecordedConversation | None = None
        self._input_format = input_format
        self._transcriber = transcriber
        self._synthesizer = synthesizer
        self._live_thread = live_thread
        self._speech_start_timeout_seconds = speech_start_timeout_seconds
        self._events: asyncio.Queue[models.BackendEvent] = asyncio.Queue()
        self._audio: asyncio.Queue[models.BackendAudio] = asyncio.Queue(maxsize=4)
        self._output = SpokenOutput(
            synthesizer, self._events, self._audio, self._start_recording
        )
        self._turn: TurnRef | None = None
        # What the active turn's response said aloud; None for announcements.
        self._timeline: SpeechTimeline | None = None
        self._input: asyncio.Queue[bytes] | None = None
        self._input_ended = False
        self._turn_task: asyncio.Task[None] | None = None
        self._in_conversation = False
        self._room_id: str | None = None
        self._last_request_origin: _RequestOrigin | None = None
        self._follow_up = True
        self._closed = False

    @property
    def input_format(self) -> AudioFormat:
        return self._input_format

    @property
    def output_format(self) -> AudioFormat:
        return self._synthesizer.output_format

    async def events(self) -> AsyncIterator[models.BackendEvent]:
        while True:
            event = await self._events.get()
            yield event
            if isinstance(event, models.SessionClosed):
                return

    async def output_audio(self) -> AsyncIterator[models.BackendAudio]:
        while True:
            try:
                yield await self._audio.get()
            except asyncio.QueueShutDown:
                return

    async def start_turn(self, request: models.StartTurn) -> models.StartedTurn:
        self._enter_turn()
        self._room_id = request.room_id
        self._follow_up = True
        turn = self._listen(barge_in=request.activation is ActivationKind.BARGE_IN)
        return models.StartedTurn(turn=turn)

    async def start_assistant_turn(
        self,
        prompt: str,
        *,
        room_id: str | None = None,
        follow_up: bool = True,
        verbatim: bool = False,
    ) -> models.StartedTurn:
        self._enter_turn()
        self._synthesizer.warm_up()
        self._room_id = room_id
        self._last_request_origin = None
        self._follow_up = follow_up
        turn = TurnRef(uuid4())
        self._turn = turn
        self._input = None
        # An announcement is read out as given; the thread never sees it.
        timeline = None if verbatim else self._start_timeline()
        origin = VoiceOrigin(room_id) if room_id is not None else None
        token = VOICE_ORIGIN.set(origin)
        try:
            self._turn_task = asyncio.create_task(self._respond(turn, prompt, timeline))
        finally:
            VOICE_ORIGIN.reset(token)
        return models.StartedTurn(turn=turn)

    async def send_input(self, turn: TurnRef, frame: AudioFrame) -> None:
        microphone = self._input
        if self._turn == turn and microphone is not None:
            # The recognizer may finish while the uploader is waiting.
            with contextlib.suppress(asyncio.QueueShutDown):
                await microphone.put(frame.pcm)

    async def end_input(self, turn: TurnRef, next_sequence: int) -> None:
        if self._turn == turn and self._input is not None:
            self._input_ended = True
            self._input.shutdown()

    def _enter_turn(self) -> None:
        if self._turn is not None:
            raise TurnAlreadyActiveError("A voice turn is already active")
        if self._closed:
            raise RuntimeError("The voice session is closed")
        if not self._in_conversation:
            self._in_conversation = True
            started_at = datetime.now().astimezone()
            self._conversation = RecordedConversation(uuid4(), started_at)
            self._events.put_nowait(models.ConversationStarted())

    def _listen(self, *, barge_in: bool = False) -> TurnRef:
        # The user is still speaking, so the speech connection can reopen unnoticed.
        self._synthesizer.warm_up()
        turn = TurnRef(uuid4())
        microphone: asyncio.Queue[bytes] = asyncio.Queue(maxsize=16)
        self._turn = turn
        self._input = microphone
        self._input_ended = False
        timeline = self._start_timeline()
        self._turn_task = asyncio.create_task(
            self._run_turn(turn, microphone, timeline, barge_in)
        )
        return turn

    def _start_timeline(self) -> SpeechTimeline:
        timeline = SpeechTimeline(self._synthesizer.output_format)
        self._timeline = timeline
        return timeline

    async def _run_turn(
        self,
        turn: TurnRef,
        microphone: asyncio.Queue[bytes],
        timeline: SpeechTimeline,
        barge_in: bool,
    ) -> None:
        with self._voice_turn_span(turn, RecordingRole.USER) as turn_span:
            await self._run_traced_turn(turn, microphone, timeline, barge_in, turn_span)

    async def _run_traced_turn(
        self,
        turn: TurnRef,
        microphone: asyncio.Queue[bytes],
        timeline: SpeechTimeline,
        barge_in: bool,
        turn_span: Span,
    ) -> None:
        reply = None
        sample = bytearray() if self._speaker_recognizer is not None else None
        recording = self._start_recording(
            turn, RecordingRole.USER, self._input_format, turn_span
        )
        transcript: str | None = None
        early_reply = None
        if self._early_response is not EarlyResponse.OFF:
            speculate = self._early_response is EarlyResponse.SPECULATE

            async def prepare_early(transcript: str) -> _Reply:
                return await self._prepare(
                    turn, transcript, sample, barge_in, speculate=speculate
                )

            early_reply = _EarlyReply(prepare_early, self._discard)
        try:
            transcript = await self._transcribe(
                turn, microphone, sample, recording, early_reply
            )
            if recording is not None:
                recording.add_text(transcript)
            if not transcript.strip():
                self._events.put_nowait(models.TurnDiscarded(turn))
                await self._end_conversation("inactivity")
                return
            started = asyncio.get_running_loop().time()
            if early_reply is not None:
                reply = await early_reply.take(transcript)
                logger.info(
                    "Reply %s prepared before the end of the turn",
                    "was" if reply is not None else "was not",
                )
            if reply is None:
                reply = await self._prepare(
                    turn, transcript, sample, barge_in, speculate=False
                )
            self._events.put_nowait(models.TranscriptCompleted(turn, reply.speaker))
            speaker_name = reply.speaker.name if reply.speaker is not None else None
            record_heard(turn_span, transcript, speaker_name)
            self._last_request_origin = reply.request_origin
            failed_command = None
            if reply.command is not None:
                failed_command = await self._carry_out(
                    turn, reply, reply.command, started, turn_span
                )
                if failed_command is None:
                    return
            answer = reply.answer
            if answer is None:
                answer = await self._begin_answer(reply, failed_command=failed_command)
            else:
                self._live_thread.confirm()
            self._note_thread(turn_span)
            token = VOICE_ORIGIN.set(self._voice_origin(reply.request_origin))
            try:
                await self._answer(
                    turn,
                    answer,
                    started,
                    turn_span,
                    timeline,
                    acknowledgement=reply.acknowledgement,
                )
            finally:
                VOICE_ORIGIN.reset(token)
        except Exception as error:
            logger.exception("Voice turn %s failed", turn.id)
            await self._fail(turn, error)
        finally:
            microphone.shutdown(immediate=True)
            if recording is not None:
                speaker = None
                if reply is not None and reply.speaker is not None:
                    speaker = reply.speaker.name
                recording.finish(interrupted=transcript is None, speaker=speaker)
            if early_reply is not None:
                await early_reply.withdraw()
            if reply is not None and reply.acknowledgement is not None:
                reply.acknowledgement.cancel()
                await asyncio.gather(reply.acknowledgement, return_exceptions=True)

    async def _prepare(
        self,
        turn: TurnRef,
        transcript: str,
        sample: bytearray | None,
        barge_in: bool,
        *,
        speculate: bool,
    ) -> _Reply:
        """Identify the speaker, look for a direct command, and otherwise start
        the acknowledgement and, to speculate, the answer.

        Nothing prepared here reaches the user or acts for them: a recognized
        command is not carried out yet, and a tentative answer plays nothing and
        runs no tool until it is confirmed. So the reply can be prepared before
        the user has surely finished and dropped when they go on.
        """
        speaker = await self._identify(turn, sample)
        name = speaker.name if speaker is not None else None
        request_origin = _RequestOrigin(self._room_id, name)
        # A withdrawn tentative answer may have ended the turn the user spoke over.
        steering = (
            barge_in
            and self._last_request_origin == request_origin
            and self._live_thread.state is ThreadState.PAUSED
        )
        # What the user says over a response belongs to it, so the model reads it.
        if not steering and self._recognize_command is not None:
            command = await _command_for(transcript, self._recognize_command)
            if command is not None:
                return _Reply(
                    transcript, speaker, request_origin, steering, None, None, command
                )
        acknowledgement = None
        if self._acknowledge is not None:
            acknowledgement = asyncio.create_task(
                self._acknowledge(transcript, steering=steering)
            )
        reply = _Reply(
            transcript, speaker, request_origin, steering, acknowledgement, None
        )
        # A correction steers the running turn, which cannot be taken back.
        if not speculate or steering:
            return reply
        try:
            answer = await self._begin_answer(reply, tentative=True)
        except BaseException:
            if acknowledgement is not None:
                acknowledgement.cancel()
            # Cancelled once the tentative turn had begun, so it must not stay.
            if self._live_thread.state is ThreadState.RUNNING:
                await self._live_thread.withdraw()
            raise
        return _Reply(
            transcript, speaker, request_origin, steering, acknowledgement, answer
        )

    @traced
    async def _identify(
        self, turn: TurnRef, sample: bytearray | None
    ) -> SpeakerMatch | None:
        if self._speaker_recognizer is None or sample is None:
            return None
        try:
            return await asyncio.to_thread(
                self._speaker_recognizer.identify, bytes(sample)
            )
        except Exception:
            logger.exception("Could not identify the speaker for turn %s", turn.id)
            return SpeakerMatch()

    async def _carry_out(
        self,
        turn: TurnRef,
        reply: _Reply,
        command: RecognizedCommand,
        started: float,
        turn_span: Span,
    ) -> str | None:
        """Carry out the reply's command and end the turn with what it says.

        Returns None once it is done, or why it failed, for the model to answer
        the request instead. A command opens no follow-up: the user asked for
        one thing, and an open microphone would listen to the music.
        """
        token = VOICE_ORIGIN.set(self._voice_origin(reply.request_origin))
        try:
            try:
                async with asyncio.timeout(_COMMAND_TIMEOUT_SECONDS):
                    outcome = await command.run()
            except Exception as error:
                # Each integration fails in its own way, and a hanging device
                # times out; the model then takes the request over.
                logger.exception(
                    "The command %s failed in voice turn %s", command.name, turn.id
                )
                failure = f"{command.name} ({type(error).__name__}: {error})"
                record_command(turn_span, command.name, f"failed: {failure}")
                return failure
            await self._live_thread.stop()
            await self._live_thread.record_command(
                reply.transcript, outcome.summary, spoken=outcome.spoken
            )
        finally:
            VOICE_ORIGIN.reset(token)
        self._note_thread(turn_span)
        record_command(turn_span, command.name, outcome.summary)
        logger.info("Voice turn %s ran the command %s", turn.id, command.name)
        self._follow_up = False
        # Like an announcement, what a command says is no answer of the model's
        # that an interruption could cut short in the thread.
        self._timeline = None
        await self._conclude(turn, outcome, started, turn_span)
        return None

    async def _conclude(
        self, turn: TurnRef, outcome: CommandOutcome, started: float, turn_span: Span
    ) -> None:
        if outcome.spoken is None:
            # Nothing to play, so the turn ends without opening the output,
            # which on a network speaker would duck the music.
            await self.playback_completed(turn)
            return
        async with aclosing(_announcement_text(outcome.spoken)) as phrases:
            await self._output.speak(turn, phrases, started, turn_span)

    async def _begin_answer(
        self,
        reply: _Reply,
        *,
        tentative: bool = False,
        failed_command: str | None = None,
    ) -> AsyncGenerator[StreamItem[None]]:
        token = VOICE_ORIGIN.set(self._voice_origin(reply.request_origin))
        try:
            if reply.steering:
                return await self._live_thread.resume(reply.transcript)
            await self._live_thread.stop()
            return await self._live_thread.start(
                reply.transcript, tentative=tentative, failed_command=failed_command
            )
        finally:
            VOICE_ORIGIN.reset(token)

    async def _discard(self, reply: _Reply) -> None:
        if reply.acknowledgement is not None:
            reply.acknowledgement.cancel()
            await asyncio.gather(reply.acknowledgement, return_exceptions=True)
        if reply.answer is not None:
            await reply.answer.aclose()
            await self._live_thread.withdraw()

    def _voice_origin(self, request_origin: _RequestOrigin) -> VoiceOrigin | None:
        if request_origin.room_id is None:
            return None
        return VoiceOrigin(request_origin.room_id, request_origin.speaker)

    async def _respond(
        self, turn: TurnRef, prompt: str, timeline: SpeechTimeline | None
    ) -> None:
        """Answer ``prompt`` in the thread, or without a timeline read it out as is."""
        with self._voice_turn_span(turn, RecordingRole.ASSISTANT) as turn_span:
            try:
                started = asyncio.get_running_loop().time()
                if timeline is None:
                    async with aclosing(_announcement_text(prompt)) as phrases:
                        await self._output.speak(turn, phrases, started, turn_span)
                else:
                    await self._live_thread.stop()
                    answer = await self._live_thread.start(prompt)
                    self._note_thread(turn_span)
                    await self._answer(
                        turn, answer, started, turn_span, timeline=timeline
                    )
            except Exception as error:
                logger.exception("Voice turn %s failed", turn.id)
                await self._fail(turn, error)

    def _voice_turn_span(
        self, turn: TurnRef, initiated_by: RecordingRole
    ) -> AbstractContextManager[Span]:
        conversation_id = None
        if self._conversation is not None:
            conversation_id = self._conversation.id
        return voice_turn_span(
            turn.id,
            conversation_id=conversation_id,
            room_id=self._room_id,
            initiated_by=initiated_by,
        )

    def _note_thread(self, turn_span: Span) -> None:
        thread_id = self._live_thread.thread_id
        if thread_id is not None:
            record_thread(turn_span, thread_id)

    async def _fail(self, turn: TurnRef, error: Exception) -> None:
        self._events.put_nowait(models.TurnFailed(turn, str(error)))
        await self._end_conversation("error")

    @traced
    async def _transcribe(
        self,
        turn: TurnRef,
        microphone: asyncio.Queue[bytes],
        sample: bytearray | None,
        recording: TurnRecording | None,
        early_reply: "_EarlyReply | None",
    ) -> str:
        audio = _microphone_frames(microphone, sample, recording)
        stream = self._transcriber.recognize(audio)
        heard_speech = False
        deadline = asyncio.timeout(self._speech_start_timeout_seconds)
        async with aclosing(audio), aclosing(stream):
            try:
                async with deadline:
                    async for event in stream:
                        match event:
                            case FinalTranscript(text=text):
                                return text
                            case LikelyTranscript(text=text) if early_reply is not None:
                                await early_reply.begin(text)
                            case SpeechResumed() if early_reply is not None:
                                await early_reply.withdraw()
                            case SpeechDetected() if not heard_speech:
                                heard_speech = True
                                deadline.reschedule(None)
                                self._events.put_nowait(models.InputSpeechStarted(turn))
            except TimeoutError:
                if not deadline.expired():
                    raise
                return ""
        if not self._input_ended or heard_speech:
            raise ConnectionError(
                "Speech recognition closed before the final transcript"
            )
        return ""

    async def _answer(
        self,
        turn: TurnRef,
        answer: AsyncGenerator[StreamItem[None]],
        started: float,
        turn_span: Span,
        timeline: SpeechTimeline,
        *,
        acknowledgement: asyncio.Task[str | None] | None = None,
    ) -> None:
        async with aclosing(answer) as stream:
            deltas = self._text_deltas(turn, stream)
            phrases = speakable_phrases(deltas)
            spoken = timeline.answer(phrases)
            async with aclosing(deltas), aclosing(phrases), aclosing(spoken):
                if acknowledgement is None:
                    await self._output.speak(
                        turn, spoken, started, turn_span, timeline=timeline
                    )
                else:
                    settled = partial(self._acknowledgement_settled, turn_span, started)
                    led_phrases = acknowledged_phrases(spoken, acknowledgement, settled)
                    async with led_phrases as led:
                        await self._output.speak(
                            turn, led, started, turn_span, timeline=timeline
                        )

    def _acknowledgement_settled(
        self,
        turn_span: Span,
        started: float,
        outcome: AcknowledgementOutcome,
        text: str | None,
    ) -> None:
        record_acknowledgement(turn_span, outcome, text, elapsed_ms(started))
        if outcome is AcknowledgementOutcome.SPOKEN and text:
            # The answer's next step learns what the user already heard.
            self._live_thread.acknowledged(text)

    async def _text_deltas(
        self, turn: TurnRef, stream: AsyncIterator[StreamItem[None]]
    ) -> AsyncGenerator[str]:
        streamed_text = StreamedText()
        async for event in stream:
            match event:
                case agent_events.TextDeltaEvent():
                    yield streamed_text.format_delta(event)
                case agent_events.ToolCallRequestedEvent(call=call):
                    self._events.put_nowait(
                        models.AssistantToolStarted(turn, call.name)
                    )
                case agent_events.ToolCallFinishedEvent(call=call):
                    self._events.put_nowait(
                        models.AssistantToolCompleted(turn, call.name)
                    )

    def _start_recording(
        self,
        turn: TurnRef,
        role: RecordingRole,
        audio_format: AudioFormat,
        turn_span: Span,
    ) -> TurnRecording | None:
        if self._recorder is None or self._conversation is None:
            return None
        return TurnRecording(
            self._recorder,
            self._conversation,
            turn,
            role=role,
            audio_format=audio_format,
            room_id=self._room_id,
            turn_span=turn_span,
        )

    async def playback_completed(self, turn: TurnRef) -> None:
        if self._turn != turn:
            return
        self._events.put_nowait(models.TurnCompleted(turn))
        if not self._follow_up:
            await self._end_conversation("completed")
            return
        follow_up = self._listen()
        self._events.put_nowait(models.TurnStarted(follow_up))

    async def interrupt(
        self, turn: TurnRef, interruption: models.Interruption | None
    ) -> None:
        if self._turn != turn:
            return
        task = self._turn_task
        timeline = self._timeline
        self._turn = None
        self._timeline = None
        if interruption is not None:
            self._live_thread.pause()
            if timeline is not None:
                timeline.interrupt(interruption.played_seconds)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self._input is not None:
            self._input.shutdown(immediate=True)
        if interruption is None:
            await self._end_conversation("interrupted")
        elif timeline is not None:
            reply = timeline.reply(turn.id)
            notice = await self._notice_interruption(reply)
            if notice is not None:
                await self._live_thread.append_context(notice)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._turn is not None:
                await self.interrupt(self._turn, None)
            elif self._in_conversation:
                await self._end_conversation("closed")
        finally:
            self._audio.shutdown(immediate=True)
            self._events.put_nowait(models.SessionClosed("closed"))

    async def _end_conversation(self, reason: str) -> None:
        await self._live_thread.close()
        self._turn = None
        self._timeline = None
        self._in_conversation = False
        self._last_request_origin = None
        self._events.put_nowait(models.ConversationEnded(reason))


class _EarlyReply:
    """The reply prepared for a likely transcript while the user may go on speaking."""

    def __init__(
        self,
        prepare: Callable[[str], Coroutine[None, None, _Reply]],
        discard: Callable[[_Reply], Awaitable[None]],
    ) -> None:
        self._prepare = prepare
        self._discard = discard
        self._transcript: str | None = None
        self._preparation: asyncio.Task[_Reply] | None = None

    async def begin(self, transcript: str) -> None:
        await self.withdraw()
        self._transcript = transcript
        self._preparation = asyncio.create_task(self._prepare(transcript))

    async def take(self, transcript: str) -> _Reply | None:
        """The reply prepared for ``transcript``; None when there is none for it."""
        preparation = self._preparation
        if preparation is None or self._transcript != transcript:
            await self.withdraw()
            return None
        self._preparation = None
        self._transcript = None
        return await preparation

    async def withdraw(self) -> None:
        """Drop the prepared reply, finished or not."""
        preparation = self._preparation
        self._preparation = None
        self._transcript = None
        if preparation is None:
            return
        preparation.cancel()
        # Unlike awaiting the task, this never mistakes our own cancellation for its.
        await asyncio.wait((preparation,))
        if preparation.cancelled():
            return
        error = preparation.exception()
        if error is not None:
            logger.error(
                "Could not prepare the reply before the end of the turn",
                exc_info=error,
            )
            return
        reply = preparation.result()
        await self._discard(reply)


async def _command_for(
    transcript: str, recognize_command: CommandRecognition
) -> RecognizedCommand | None:
    try:
        return await recognize_command(transcript)
    except Exception:
        # A command is a shortcut: whatever breaks its recognition, the model
        # still answers the turn.
        logger.exception("Could not look for a direct command")
        return None


async def _microphone_frames(
    microphone: asyncio.Queue[bytes],
    sample: bytearray | None,
    recording: TurnRecording | None,
) -> AsyncGenerator[bytes]:
    while True:
        try:
            frame = await microphone.get()
        except asyncio.QueueShutDown:
            return
        if sample is not None:
            sample.extend(frame)
            # Keep recent audio so a long wake/follow-up pause cannot fill the sample.
            del sample[: -12 * 16_000 * 2]
        if recording is not None:
            recording.add_audio(frame)
        yield frame


async def _announcement_text(message: str) -> AsyncGenerator[str]:
    yield message
