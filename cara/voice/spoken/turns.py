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

from harnessed.events import (
    TextDeltaEvent,
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
)
from harnessed.events.stream import StreamItem
from harnessed.models import InputOrigin, UserMessage
from harnessed.tracing import Span, traced

from cara.agent import LiveThread, StreamedText, ThreadState
from cara.audio import AudioFormat, AudioFrame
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
from cara.voice.fast_path import (
    CommandCatalog,
    CommandRecognition,
    CommandSource,
    VoiceCommand,
)
from cara.voice.hooks import SpokenReply, interruption_notice
from cara.voice.recording import (
    RecordedConversation,
    RecordingRole,
    VoiceRecorder,
)
from cara.voice.tracing import (
    VOICE_COMMAND,
    VOICE_COMMAND_FAILED,
    VOICE_COMMAND_MS,
    record_acknowledgement,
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

_COMMAND_TIMEOUT_SECONDS = 4
_SPEAKER_SAMPLE_SECONDS = 12
_SPEAKER_SAMPLE_BYTES = _SPEAKER_SAMPLE_SECONDS * 16_000 * 2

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
    command: VoiceCommand | None = None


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
        early_response: EarlyResponse = EarlyResponse.OFF,
        commands_for: CommandSource | None = None,
        command_recognition: CommandRecognition | None = None,
        recorder: VoiceRecorder | None = None,
        notice_interruption: NoticeInterruption = interruption_notice,
    ) -> None:
        if speaker_recognizer is not None and input_format != AudioFormat():
            raise ValueError("Speaker recognition requires 16 kHz mono PCM16")
        self._speaker_recognizer = speaker_recognizer
        self._acknowledge = acknowledge
        self._early_response = early_response
        self._commands_for = commands_for
        self._command_recognition = command_recognition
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
        # What Cara said before the user's next turn, which it likely answers.
        self._previous_reply: str | None = None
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
            self._run_turn(
                turn,
                microphone,
                timeline,
                barge_in,
                previous_reply=self._previous_reply,
            )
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
        *,
        previous_reply: str | None,
    ) -> None:
        with self._voice_turn_span(turn, RecordingRole.USER) as turn_span:
            await self._run_traced_turn(
                turn,
                microphone,
                timeline,
                barge_in,
                turn_span,
                previous_reply=previous_reply,
            )

    async def _run_traced_turn(
        self,
        turn: TurnRef,
        microphone: asyncio.Queue[bytes],
        timeline: SpeechTimeline,
        barge_in: bool,
        turn_span: Span,
        *,
        previous_reply: str | None,
    ) -> None:
        reply = None
        sample = bytearray() if self._speaker_recognizer is not None else None
        recording = self._start_recording(
            turn, RecordingRole.USER, self._input_format, turn_span
        )
        transcript: str | None = None
        early_reply = None
        commands = CommandCatalog()
        if self._early_response is not EarlyResponse.OFF:
            speculate = self._early_response is EarlyResponse.SPECULATE

            async def prepare_early(transcript: str) -> _Reply:
                return await self._prepare(
                    turn, transcript, sample, barge_in, commands, speculate=speculate
                )

            early_reply = _EarlyReply(prepare_early, self._discard)
        try:
            # Interruptions steer the running turn. In particular, "Stopp" during
            # Cara's reply must not unexpectedly stop music in the room.
            transcriber = self._transcriber
            if not barge_in and self._commands_for is not None:
                try:
                    commands = await self._commands_for(self._room_id)
                    if self._command_recognition is not None and commands.phrases:
                        transcriber = self._command_recognition(commands, transcriber)
                except Exception:
                    # A provider failed before any action or audio consumption.
                    logger.exception("Could not prepare voice commands")
                    commands = CommandCatalog()
            transcript = await self._transcribe(
                turn,
                microphone,
                sample,
                recording,
                early_reply,
                transcriber=transcriber,
                keyterms=commands.keyterms,
                previous_reply=previous_reply,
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
                    turn, transcript, sample, barge_in, commands, speculate=False
                )
            self._events.put_nowait(models.TranscriptCompleted(turn, reply.speaker))
            speaker_name = reply.speaker.name if reply.speaker is not None else None
            record_heard(turn_span, transcript, speaker_name)
            if speaker_name is not None:
                logger.info('Heard from %s: "%s"', speaker_name, transcript)
            else:
                logger.info('Heard: "%s"', transcript)
            self._last_request_origin = reply.request_origin
            if reply.command is not None:
                await self._execute_command(
                    turn, reply, reply.command, started, turn_span
                )
                return
            answer = reply.answer
            if answer is None:
                answer = await self._begin_answer(reply)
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
        commands: CommandCatalog,
        *,
        speculate: bool,
    ) -> _Reply:
        """Identify the speaker and prepare the acknowledgement and tentative answer.

        Confirmation releases a tentative answer for playback and tool use.
        Preparation can begin before the user finishes and be discarded if they
        keep speaking.
        """
        speaker = await self._identify(turn, sample)
        name = speaker.name if speaker is not None else None
        request_origin = _RequestOrigin(self._room_id, name)
        if command := commands.match(transcript):
            return _Reply(
                transcript, speaker, request_origin, False, None, None, command
            )
        # A withdrawn tentative answer may have ended the turn the user spoke over.
        steering = (
            barge_in
            and self._last_request_origin == request_origin
            and self._live_thread.state is ThreadState.PAUSED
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

    async def _execute_command(
        self,
        turn: TurnRef,
        reply: _Reply,
        command: VoiceCommand,
        started: float,
        turn_span: Span,
    ) -> None:
        token = VOICE_ORIGIN.set(self._voice_origin(reply.request_origin))
        try:
            await self._live_thread.stop()
            turn_span.set_attribute(VOICE_COMMAND, command.summary)
            try:
                async with asyncio.timeout(_COMMAND_TIMEOUT_SECONDS):
                    await command.execute()
            except Exception:
                # A timeout can follow a successful write. Never replay a skip
                # or a volume change through the agent after attempting it.
                logger.exception("Voice command failed: %s", command.summary)
                summary = f"Could not confirm execution of {command.summary}."
                failed = True
            else:
                summary = f"Completed {command.summary}."
                failed = False
            turn_span.set_attribute(VOICE_COMMAND_FAILED, failed)
            turn_span.set_attribute(VOICE_COMMAND_MS, round(elapsed_ms(started)))
            await self._live_thread.record_command(reply.transcript, summary)
            self._note_thread(turn_span)
            if failed:
                message = "Ich konnte die Aktion nicht bestätigen."
                async with aclosing(_announcement_text(message)) as phrases:
                    await self._output.speak(turn, phrases, started, turn_span)
            else:
                end = models.BackendAudioEnd(turn)
                await self._audio.put(end)
        finally:
            VOICE_ORIGIN.reset(token)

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

    async def _begin_answer(
        self,
        reply: _Reply,
        *,
        tentative: bool = False,
    ) -> AsyncGenerator[StreamItem[None]]:
        token = VOICE_ORIGIN.set(self._voice_origin(reply.request_origin))
        try:
            if reply.steering:
                return await self._live_thread.resume(reply.transcript)
            await self._live_thread.stop()
            return await self._live_thread.start(reply.transcript, tentative=tentative)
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
                    answer = await self._live_thread.start(
                        prompt, origin=InputOrigin.APPLICATION
                    )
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
        *,
        transcriber: SpeechRecognition,
        keyterms: tuple[str, ...],
        previous_reply: str | None,
    ) -> str:
        audio = _microphone_frames(microphone, sample, recording)
        stream = transcriber.recognize(
            audio, previous_reply=previous_reply, keyterms=keyterms
        )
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
                case TextDeltaEvent():
                    yield streamed_text.format_delta(event)
                case ToolCallRequestedEvent(call=call):
                    self._events.put_nowait(
                        models.AssistantToolStarted(turn, call.name)
                    )
                case ToolCallFinishedEvent(call=call):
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
        timeline = self._timeline
        self._previous_reply = (
            timeline.reply(turn.id).text if timeline is not None else None
        )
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
            # The user spoke over Cara, so only what played reached them.
            self._previous_reply = reply.heard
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
        self._previous_reply = None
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
            del sample[:-_SPEAKER_SAMPLE_BYTES]
        if recording is not None:
            recording.add_audio(frame)
        yield frame


async def _announcement_text(message: str) -> AsyncGenerator[str]:
    yield message
