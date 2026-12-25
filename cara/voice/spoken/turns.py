import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import AbstractContextManager, aclosing
from datetime import datetime
from functools import partial
from typing import override
from uuid import uuid4

from harnessed.events import (
    TextDeltaEvent,
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
)
from harnessed.events.stream import StreamItem
from harnessed.models import InputOrigin, UserMessage
from harnessed.tracing import Span

from cara.agent import LiveThread, StreamedText
from cara.audio import AudioFormat, AudioFrame
from cara.situation import VOICE_ORIGIN, VoiceOrigin
from cara.speech import SpeechSynthesis
from cara.voice.acknowledgement import (
    Acknowledge,
    AcknowledgementOutcome,
    acknowledged_phrases,
)
from cara.voice.activation import ActivationKind
from cara.voice.fast_path import VoiceCommand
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
from .recognition import PreparedRecognition, TurnMicrophone, TurnRecognition
from .reply import EarlyReply, HeardRequest, Reply, ReplyPreparation
from .timeline import SpeechTimeline
from .turn_recording import TurnRecording
from .user_turn import UserTurn

logger = logging.getLogger(__name__)

_COMMAND_TIMEOUT_SECONDS = 4

type NoticeInterruption = Callable[[SpokenReply], Awaitable[UserMessage | None]]


class SpokenTurns(VoiceBackend):
    def __init__(
        self,
        recognition: TurnRecognition,
        synthesizer: SpeechSynthesis,
        live_thread: LiveThread,
        *,
        acknowledge: Acknowledge | None = None,
        early_response: EarlyResponse = EarlyResponse.OFF,
        recorder: VoiceRecorder | None = None,
        notice_interruption: NoticeInterruption = interruption_notice,
        on_speech: Callable[[VoiceOrigin], None] | None = None,
    ) -> None:
        self._recognition = recognition
        self._synthesizer = synthesizer
        self._live_thread = live_thread
        self._reply_preparation = ReplyPreparation(live_thread, acknowledge)
        self._early_response = early_response
        self._recorder = recorder
        self._notice_interruption = notice_interruption
        self._on_speech = on_speech
        self._conversation: RecordedConversation | None = None
        self._events: asyncio.Queue[models.BackendEvent] = asyncio.Queue()
        self._audio: asyncio.Queue[models.BackendAudio] = asyncio.Queue(maxsize=4)
        self._output = SpokenOutput(
            synthesizer, self._events, self._audio, self._start_recording
        )
        self._turn: TurnRef | None = None
        self._timeline: SpeechTimeline | None = None
        self._microphone: TurnMicrophone | None = None
        self._turn_task: asyncio.Task[None] | None = None
        self._in_conversation = False
        self._room_id: str | None = None
        self._follow_up = True
        self._previous_reply: str | None = None
        self._closed = False

    @property
    def input_format(self) -> AudioFormat:
        return self._recognition.input_format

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
        self._reply_preparation.forget()
        self._follow_up = follow_up
        turn = TurnRef(uuid4())
        self._turn = turn
        self._microphone = None
        timeline = None if verbatim else self._start_timeline()
        origin = VoiceOrigin(room_id) if room_id is not None else None
        token = VOICE_ORIGIN.set(origin)
        try:
            self._turn_task = asyncio.create_task(self._respond(turn, prompt, timeline))
        finally:
            VOICE_ORIGIN.reset(token)
        return models.StartedTurn(turn=turn)

    async def send_input(self, turn: TurnRef, frame: AudioFrame) -> None:
        if self._turn == turn and self._microphone is not None:
            await self._microphone.add(frame.pcm)

    @override
    async def end_input(self, turn: TurnRef, next_sequence: int) -> None:
        if self._turn == turn and self._microphone is not None:
            self._microphone.end()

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
        self._synthesizer.warm_up()
        turn = TurnRef(uuid4())
        microphone = self._recognition.open_microphone()
        self._turn = turn
        self._microphone = microphone
        timeline = self._start_timeline()
        self._turn_task = asyncio.create_task(
            self._run_turn(
                turn,
                microphone,
                timeline,
                barge_in=barge_in,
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
        microphone: TurnMicrophone,
        timeline: SpeechTimeline,
        *,
        barge_in: bool,
        previous_reply: str | None,
    ) -> None:
        with self._voice_turn_span(turn, RecordingRole.USER) as turn_span:
            recording = self._start_recording(
                turn,
                RecordingRole.USER,
                self._recognition.input_format,
                turn_span=turn_span,
            )
            user_turn = UserTurn(
                turn, microphone, timeline, span=turn_span, recording=recording
            )
            try:
                await self._take_turn(
                    user_turn, barge_in=barge_in, previous_reply=previous_reply
                )
            except Exception as error:
                logger.exception("Voice turn %s failed", turn.id)
                await self._fail(turn, error)
            finally:
                await user_turn.release()

    async def _take_turn(
        self, user_turn: UserTurn, *, barge_in: bool, previous_reply: str | None
    ) -> None:
        prepared = await self._recognition.prepare(
            self._room_id, with_commands=not barge_in
        )
        prepare_reply = partial(
            self._prepare_reply, user_turn, prepared, barge_in=barge_in
        )
        speculate = self._early_response is EarlyResponse.SPECULATE
        early_reply = EarlyReply(
            partial(prepare_reply, speculate=speculate),
            self._reply_preparation.discard,
            enabled=self._early_response is not EarlyResponse.OFF,
        )
        user_turn.expect(early_reply)
        speech_started = models.InputSpeechStarted(user_turn.ref)
        transcript = await self._recognition.transcribe(
            user_turn.microphone,
            prepared,
            early_reply,
            recording=user_turn.recording,
            previous_reply=previous_reply,
            on_speech_started=partial(self._events.put_nowait, speech_started),
        )
        user_turn.hear(transcript)
        if not transcript.strip():
            self._events.put_nowait(models.TurnDiscarded(user_turn.ref))
            await self._end_conversation("inactivity")
            return
        started = asyncio.get_running_loop().time()
        reply = await early_reply.take(transcript)
        if reply is None:
            reply = await prepare_reply(transcript, speculate=False)
        user_turn.answer_with(reply)
        self._note_request(user_turn, reply.request)
        if reply.command is None:
            await self._answer_user(user_turn, reply, started)
        else:
            await self._execute_command(
                user_turn, reply, reply.command, started=started
            )

    async def _prepare_reply(
        self,
        user_turn: UserTurn,
        prepared: PreparedRecognition,
        transcript: str,
        *,
        barge_in: bool,
        speculate: bool,
    ) -> Reply:
        speaker = await self._recognition.identify(user_turn.ref, user_turn.microphone)
        request = HeardRequest(transcript, self._room_id, speaker)
        return await self._reply_preparation.prepare(
            request, prepared.commands, barge_in=barge_in, speculate=speculate
        )

    def _note_request(self, user_turn: UserTurn, request: HeardRequest) -> None:
        completed = models.TranscriptCompleted(user_turn.ref, request.speaker)
        self._events.put_nowait(completed)
        record_heard(user_turn.span, request.transcript, request.speaker_name)
        if request.speaker_name is not None:
            logger.info('Heard from %s: "%s"', request.speaker_name, request.transcript)
        else:
            logger.info('Heard: "%s"', request.transcript)
        self._reply_preparation.remember(request)
        if self._on_speech is not None and request.origin is not None:
            self._on_speech(request.origin)

    async def _answer_user(
        self, user_turn: UserTurn, reply: Reply, started: float
    ) -> None:
        answer = reply.answer
        if answer is None:
            answer = await self._reply_preparation.begin_answer(reply)
        else:
            self._live_thread.confirm()
        self._note_thread(user_turn.span)
        token = VOICE_ORIGIN.set(reply.request.origin)
        try:
            await self._answer(
                user_turn.ref,
                answer,
                started,
                turn_span=user_turn.span,
                timeline=user_turn.timeline,
                acknowledgement=reply.acknowledgement,
            )
        finally:
            VOICE_ORIGIN.reset(token)

    async def _execute_command(
        self,
        user_turn: UserTurn,
        reply: Reply,
        command: VoiceCommand,
        *,
        started: float,
    ) -> None:
        token = VOICE_ORIGIN.set(reply.request.origin)
        try:
            await self._live_thread.stop()
            user_turn.span.set_attribute(VOICE_COMMAND, command.summary)
            succeeded = await _succeeds(command)
            command_ms = round(elapsed_ms(started))
            user_turn.span.set_attribute(VOICE_COMMAND_FAILED, not succeeded)
            user_turn.span.set_attribute(VOICE_COMMAND_MS, command_ms)
            summary = (
                f"Completed {command.summary}."
                if succeeded
                else f"Could not confirm execution of {command.summary}."
            )
            await self._live_thread.record_command(reply.request.transcript, summary)
            self._note_thread(user_turn.span)
            if succeeded:
                end = models.BackendAudioEnd(user_turn.ref)
                await self._audio.put(end)
                return
            message = "Ich konnte die Aktion nicht bestätigen."
            async with aclosing(_announcement_text(message)) as phrases:
                await self._output.speak(
                    user_turn.ref, phrases, started, turn_span=user_turn.span
                )
        finally:
            VOICE_ORIGIN.reset(token)

    async def _respond(
        self, turn: TurnRef, prompt: str, timeline: SpeechTimeline | None
    ) -> None:
        with self._voice_turn_span(turn, RecordingRole.ASSISTANT) as turn_span:
            try:
                started = asyncio.get_running_loop().time()
                if timeline is None:
                    async with aclosing(_announcement_text(prompt)) as phrases:
                        await self._output.speak(
                            turn, phrases, started, turn_span=turn_span
                        )
                else:
                    await self._live_thread.stop()
                    answer = await self._live_thread.start(
                        prompt, origin=InputOrigin.APPLICATION
                    )
                    self._note_thread(turn_span)
                    await self._answer(
                        turn, answer, started, turn_span=turn_span, timeline=timeline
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

    async def _answer(
        self,
        turn: TurnRef,
        answer: AsyncGenerator[StreamItem[None]],
        started: float,
        *,
        turn_span: Span,
        timeline: SpeechTimeline,
        acknowledgement: asyncio.Task[str | None] | None = None,
    ) -> None:
        async with aclosing(answer) as stream:
            deltas = self._text_deltas(turn, stream)
            phrases = speakable_phrases(deltas)
            spoken = timeline.answer(phrases)
            async with aclosing(deltas), aclosing(phrases), aclosing(spoken):
                if acknowledgement is None:
                    await self._output.speak(
                        turn, spoken, started, turn_span=turn_span, timeline=timeline
                    )
                else:
                    settled = partial(
                        self._acknowledgement_settled,
                        turn_span=turn_span,
                        started=started,
                    )
                    led_phrases = acknowledged_phrases(spoken, acknowledgement, settled)
                    async with led_phrases as led:
                        await self._output.speak(
                            turn, led, started, turn_span=turn_span, timeline=timeline
                        )

    def _acknowledgement_settled(
        self,
        outcome: AcknowledgementOutcome,
        text: str | None,
        *,
        turn_span: Span,
        started: float,
    ) -> None:
        record_acknowledgement(turn_span, outcome, text, settled_ms=elapsed_ms(started))
        if outcome is AcknowledgementOutcome.SPOKEN and text:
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
        *,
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
        if self._microphone is not None:
            self._microphone.close()
        if interruption is None:
            await self._end_conversation("interrupted")
        elif timeline is not None:
            reply = timeline.reply(turn.id)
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
        self._reply_preparation.forget()
        self._previous_reply = None
        self._events.put_nowait(models.ConversationEnded(reason))


async def _succeeds(command: VoiceCommand) -> bool:
    try:
        async with asyncio.timeout(_COMMAND_TIMEOUT_SECONDS):
            await command.execute()
    except Exception:
        logger.exception("Voice command failed: %s", command.summary)
        return False
    return True


async def _announcement_text(message: str) -> AsyncGenerator[str]:
    yield message
