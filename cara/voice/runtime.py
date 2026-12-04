import asyncio
import logging
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from dataclasses import dataclass, replace

from harnessed import PluginScope

from cara.agent import PromptActivation
from cara.audio import AudioFormat, AudioOutput, BufferedAudioInput
from cara.situation import RoomRouting

from . import spoken as backend
from .activation import (
    Activation,
    ActivationKind,
    ActivationSource,
    ListenActivation,
)
from .hooks import (
    BargeInSignal,
    CollectVoiceInputs,
    RespondingActivation,
)
from .input_uploader import TurnInputUploader
from .lifecycle import (
    AssistantSpeechCompleted,
    AssistantSpeechStarted,
    AssistantTextStarted,
    AssistantToolCompleted,
    AssistantToolStarted,
    AssistantTurnStarted,
    LifecycleDispatcher,
    SessionStarted,
    SessionStopped,
    UserSpeechEnded,
    UserSpeechStarted,
    UserTurnStarted,
    VoiceConversationEnded,
    VoiceConversationStarted,
    VoiceLifecycleEvent,
    VoiceOpening,
    VoiceTurnEnded,
    VoiceTurnFailed,
    VoiceTurnInterrupted,
    VoiceTurnTimedOut,
    WakeWordDetected,
)
from .playback import (
    PlaybackController,
    PlaybackFinished,
    PlaybackSignal,
    PlaybackStarted,
)
from .spoken import (
    BackendEvent,
    BackendStreamEndedError,
    StartTurn,
    TurnAlreadyActiveError,
    TurnRef,
    VoiceBackend,
)

logger = logging.getLogger(__name__)

_PRE_ROLL_SECONDS = 0.16
# Speech synthesis arrives in bursts. Holding this much back before playing
# costs some latency but keeps the voice from stuttering between phrases.
_DEFAULT_SPEECH_PREBUFFER_SECONDS = 0.75


class VoiceRuntime:
    """Owns a running voice session's turn state and drives its control flow.

    Activation sources, the backend, barge-in and playback report to a single
    control loop, which alone changes the turn state. Audio bypasses the loop:
    the microphone streams through per-turn uploaders and the backend's audio
    through the playback controller.
    """

    def __init__(
        self,
        *,
        backend: VoiceBackend,
        audio_input: BufferedAudioInput | dict[str, BufferedAudioInput],
        audio_output: AudioOutput,
        scope: PluginScope,
        max_echo_confidence: float = 0.5,
        room_routing: RoomRouting | None = None,
        speech_prebuffer_seconds: float = _DEFAULT_SPEECH_PREBUFFER_SECONDS,
    ) -> None:
        self._backend = backend
        self._microphones = _microphone_buffers(audio_input, backend.input_format)
        self._active_microphone = next(iter(self._microphones))
        self._allow_interruption = True
        self._room_routing = room_routing
        self._audio_output = audio_output
        self._signals: asyncio.Queue[_Signal] = asyncio.Queue()
        self._playback = PlaybackController(
            audio_output,
            audio_format=backend.output_format,
            notify=self._signals.put_nowait,
            prebuffer_seconds=speech_prebuffer_seconds,
        )
        self._scope = scope
        self._lifecycle = LifecycleDispatcher(scope.dispatch)
        self._max_echo_confidence = max_echo_confidence
        self._state: _TurnState = _Ready()
        self._upload: asyncio.Task[None] | None = None
        self._prompts: deque[PromptActivation] = deque()
        self._announcement: PromptActivation | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._started = False
        self._stopped = False
        self._finished = asyncio.Event()

    async def run(self) -> None:
        """Run until a source ends, the backend closes, or ``stop`` is called.

        Raises whatever failure ended the session.
        """
        if self._started:
            raise RuntimeError("A voice runtime can only run once.")
        self._started = True
        failure: BaseException | None = None
        try:
            await self._start()
            await self._run_control_loop()
        except BaseException as error:
            failure = error
            raise
        finally:
            await self._shutdown(failure)
            self._finished.set()

    async def stop(self) -> None:
        if not self._started:
            self._started = True
            await self._shutdown(None)
            return
        self._signals.put_nowait(_StopRequested())
        await self._finished.wait()

    async def _start(self) -> None:
        self._lifecycle.start()
        opening = VoiceOpening(self._playback, self._playback.observe_speech)
        await self._scope.dispatch(opening)
        for name, microphone in self._microphones.items():
            await microphone.start()
            self._supervise(f"{name} microphone capture", microphone.wait_stopped())
        self._publish(SessionStarted())
        inputs = CollectVoiceInputs()
        await self._scope.dispatch(inputs)
        for source in inputs.activations:
            self._supervise(
                f"{type(source).__name__} activations",
                self._pump_activations(source),
            )
        self._supervise("backend event stream", self._pump_backend_events())
        self._supervise("backend audio stream", self._pump_backend_audio())
        for signals in inputs.interruptions:
            self._supervise(
                "barge-in detection", self._pump_barge_in(signals()), ends_session=False
            )

    async def _run_control_loop(self) -> None:
        while True:
            match await self._signals.get():
                case _ActivationReceived(activation=activation):
                    await self._on_activation(activation)
                case _BackendEventReceived(event=event):
                    await self._on_backend_event(event)
                case _BargeInDetected(signal=signal):
                    await self._on_barge_in(signal)
                case _InputUploadFailed(turn=turn, error=error):
                    await self._on_upload_failed(turn, error)
                case PlaybackStarted(turn=turn):
                    self._on_playback_started(turn)
                case PlaybackFinished(turn=turn, error=error):
                    await self._on_playback_finished(turn, error)
                case _StopRequested(error=None):
                    return
                case _StopRequested(error=error) if error is not None:
                    raise error
            while self._prompts and isinstance(self._state, _Ready):
                if not await self._start_prompted_turn():
                    break

    async def _on_activation(self, activation: Activation) -> None:
        match activation:
            case PromptActivation():
                # Held until the session is free; the control loop starts it.
                self._prompts.append(activation)
            case ListenActivation(detection=detection):
                if not self._allow_interruption and not isinstance(self._state, _Ready):
                    return
                if (
                    activation.microphone is not None
                    and activation.microphone != self._active_microphone
                    and not isinstance(self._state, _Ready)
                ):
                    if not (
                        isinstance(self._state, _Capturing)
                        and self._state.follow_up
                        and not self._state.speech_detected
                    ):
                        return
                    previous = self._state.turn
                    await self._backend.interrupt(previous, None)
                    await self._end_turn(previous)
                await self._handle_activation(activation)
                if detection is not None and (
                    self._room_routing is None or not isinstance(self._state, _Ready)
                ):
                    self._publish(
                        WakeWordDetected(
                            name=detection.name,
                            score=detection.score,
                            sequence=detection.sequence,
                        )
                    )

    async def _handle_activation(self, activation: ListenActivation) -> None:
        match self._state:
            case _Ready():
                await self._start_turn(activation)
                return
            case _WaitingForAssistant() | _Playing() as responding:
                responding_activation = RespondingActivation(activation)
                signal = await self._scope.dispatch(responding_activation)
                if signal is not None:
                    await self._interrupt(responding.turn, signal)
                    return
        logger.info(
            "Ignoring the %s activation: voice turn %s is still active",
            activation.kind,
            self._state_turn_id(),
        )

    async def _start_prompted_turn(self) -> bool:
        scheduled = self._prompts[0]
        microphones = (self._active_microphone,)
        if scheduled.room_id is not None or self._room_routing is not None:
            try:
                if self._room_routing is None:
                    raise ValueError("Room configuration was removed")
                microphones = await self._room_routing.select_room(scheduled.room_id)
            except Exception:
                # Device-specific failures must never redirect a private announcement.
                logger.exception(
                    "Cannot deliver announcement to room %s", scheduled.room_id
                )
                self._prompts.popleft()
                scheduled.finish(played=False)
                return True
        try:
            started = await self._backend.start_assistant_turn(
                scheduled.prompt,
                room_id=scheduled.room_id,
                follow_up=bool(microphones) and not scheduled.verbatim,
                verbatim=scheduled.verbatim,
            )
        except TurnAlreadyActiveError:
            # The backend still listens for a follow-up or ends its turn; its
            # next event brings the runtime back here.
            logger.debug("Holding the assistant's prompt until the backend is free")
            return False
        self._prompts.popleft()
        self._announcement = scheduled
        self._allow_interruption = bool(microphones)
        if microphones:
            self._active_microphone = microphones[0]
        await self._await_assistant(started.turn)
        return True

    async def _on_barge_in(self, signal: BargeInSignal) -> None:
        if not self._allow_interruption:
            return
        if (
            signal.microphone is not None
            and signal.microphone != self._active_microphone
        ):
            return
        match self._state:
            case _WaitingForAssistant() | _Playing() as responding:
                await self._interrupt(responding.turn, signal)
            case _:
                # While the user holds the floor, their speech is the turn.
                logger.debug(
                    "Ignoring barge-in at sequence %d: the assistant is not responding",
                    signal.sequence,
                )

    async def _interrupt(self, turn: TurnRef, signal: BargeInSignal) -> None:
        logger.info(
            "Barge-in at sequence %d interrupts voice turn %s", signal.sequence, turn.id
        )
        played_seconds = await self._playback.interrupt()
        self._publish(VoiceTurnInterrupted(turn_id=turn.id))
        interruption = backend.Interruption(signal.sequence, played_seconds)
        await self._backend.interrupt(turn, interruption)
        await self._end_turn(turn)
        activation = ListenActivation(
            sequence=signal.sequence, kind=ActivationKind.BARGE_IN
        )
        await self._start_turn(activation)

    async def _start_turn(self, activation: ListenActivation) -> None:
        microphone = activation.microphone or self._active_microphone
        room_id = None
        if self._room_routing is not None:
            try:
                room_id = await self._room_routing.accept_microphone(microphone)
            except Exception:
                # Network outputs may be offline. Never answer on the previous speaker.
                logger.exception("Cannot route speech for microphone %s", microphone)
                return
        request = StartTurn(
            activation=activation.kind,
            pre_roll_sequence=activation.sequence,
            room_id=room_id,
        )
        try:
            started = await self._backend.start_turn(request)
        except TurnAlreadyActiveError:
            logger.warning(
                "The backend refused the %s activation: it already has an "
                "active voice turn",
                activation.kind,
            )
            return
        self._active_microphone = microphone
        self._allow_interruption = True
        await self._begin_capture(
            started.turn,
            from_sequence=activation.sequence,
            end_after=activation.speech_start_timeout_seconds,
        )

    async def _on_backend_event(self, event: BackendEvent) -> None:
        match event:
            case backend.ConversationStarted():
                self._publish(VoiceConversationStarted())
            case backend.ConversationEnded(reason=reason):
                self._publish(VoiceConversationEnded(reason=reason))
            case backend.TurnStarted(turn=turn) if isinstance(self._state, _Ready):
                if self._room_routing is not None:
                    try:
                        await self._room_routing.accept_microphone(
                            self._active_microphone
                        )
                    except Exception:
                        logger.exception("Cannot route the follow-up turn")
                        await self._backend.interrupt(turn, None)
                        return
                await self._begin_capture(turn, follow_up=True)
            case backend.TranscriptUpdated(turn=turn):
                self._on_user_speech(turn)
            case backend.TranscriptCompleted() as completed:
                await self._on_transcript_completed(completed)
            case backend.AssistantTextStarted(turn=turn):
                self._publish(AssistantTextStarted(turn_id=turn.id))
            case backend.AssistantToolStarted(turn=turn, name=name):
                self._publish(AssistantToolStarted(turn_id=turn.id, name=name))
            case backend.AssistantToolCompleted(turn=turn, name=name):
                self._publish(AssistantToolCompleted(turn_id=turn.id, name=name))
            case backend.TurnCompleted(turn=turn):
                await self._end_turn(turn)
            case backend.TurnDiscarded(turn=turn):
                if turn == self._active_turn:
                    self._publish(VoiceTurnTimedOut(turn_id=turn.id))
                await self._end_turn(turn)
            case backend.TurnFailed(turn=turn, message=message):
                if turn == self._active_turn:
                    self._publish(VoiceTurnFailed(turn_id=turn.id, message=message))
                await self._end_turn(turn)

    async def _begin_capture(
        self,
        turn: TurnRef,
        *,
        from_sequence: int | None = None,
        end_after: float | None = None,
        follow_up: bool = False,
    ) -> None:
        self._state = _Capturing(turn, follow_up=follow_up)
        await self._playback.select(turn)
        self._publish(UserTurnStarted(turn_id=turn.id))
        microphone = self._microphones[self._active_microphone]
        reader = await microphone.open_reader(
            from_sequence=from_sequence,
            pre_roll_seconds=_PRE_ROLL_SECONDS,
        )
        uploader = TurnInputUploader(
            self._backend,
            turn,
            reader,
            max_echo_confidence=self._max_echo_confidence,
            end_after=end_after,
        )
        self._upload = self._spawn(
            self._upload_input(turn, uploader), name=f"voice-input-{turn.id}"
        )

    async def _on_transcript_completed(
        self, completed: backend.TranscriptCompleted
    ) -> None:
        turn = completed.turn
        capturing = self._state
        if not isinstance(capturing, _Capturing) or capturing.turn != turn:
            logger.debug("Ignoring the transcript of inactive voice turn %s", turn.id)
            return
        await self._stop_upload()
        if not capturing.speech_detected:
            self._publish(UserSpeechStarted(turn_id=turn.id))
        self._publish(UserSpeechEnded(turn_id=turn.id, speaker=completed.speaker))
        await self._await_assistant(turn)

    async def _await_assistant(self, turn: TurnRef) -> None:
        self._state = _WaitingForAssistant(turn)
        await self._playback.select(turn)
        self._publish(AssistantTurnStarted(turn_id=turn.id))

    def _on_user_speech(self, turn: TurnRef) -> None:
        # Transcription is what distinguishes speech from an open microphone,
        # so a follow-up turn only counts as speech once the backend hears it.
        match self._state:
            case _Capturing(speech_detected=False) as capturing if (
                capturing.turn == turn
            ):
                self._state = replace(capturing, speech_detected=True)
                self._publish(UserSpeechStarted(turn_id=turn.id))

    async def _on_upload_failed(self, turn: TurnRef, error: Exception) -> None:
        if turn != self._active_turn:
            return
        logger.error(
            "Uploading the input of voice turn %s failed", turn.id, exc_info=error
        )
        await self._fail_turn(turn, error)

    def _on_playback_started(self, turn: TurnRef) -> None:
        match self._state:
            case _WaitingForAssistant() as waiting if waiting.turn == turn:
                self._state = _Playing(turn)
                self._publish(AssistantSpeechStarted(turn_id=turn.id))

    async def _on_playback_finished(
        self, turn: TurnRef, error: Exception | None
    ) -> None:
        if turn != self._active_turn:
            logger.info(
                "Not reporting playback of voice turn %s: the active turn is %s",
                turn.id,
                self._state_turn_id(),
            )
            return
        if error is not None:
            logger.error("Playing voice turn %s failed", turn.id, exc_info=error)
            await self._fail_turn(turn, error)
            return
        self._publish(AssistantSpeechCompleted(turn_id=turn.id))
        if self._announcement is not None:
            self._announcement.finish(played=True)
        await self._backend.playback_completed(turn)

    async def _fail_turn(self, turn: TurnRef, error: Exception) -> None:
        # The backend would otherwise wait for this turn forever.
        self._publish(VoiceTurnFailed(turn_id=turn.id, message=str(error)))
        await self._backend.interrupt(turn, None)
        await self._end_turn(turn)

    async def _release_active_turn(self, failure: BaseException | None) -> None:
        turn = self._active_turn
        if turn is None:
            return
        await self._stop_upload()
        if isinstance(failure, Exception):
            self._publish(VoiceTurnFailed(turn_id=turn.id, message=str(failure)))
        try:
            await self._backend.interrupt(turn, None)
        except Exception:
            logger.warning(
                "Could not interrupt voice turn %s while stopping",
                turn.id,
                exc_info=True,
            )
        await self._end_turn(turn)

    async def _end_turn(self, turn: TurnRef) -> None:
        if turn != self._active_turn:
            logger.info(
                "Ignoring the end of voice turn %s: the active turn is %s",
                turn.id,
                self._state_turn_id(),
            )
            return
        await self._stop_upload()
        await self._playback.release(turn)
        if self._announcement is not None:
            self._announcement.finish(played=False)
            self._announcement = None
        self._state = _Ready()
        logger.info("Voice turn %s ended", turn.id)
        self._publish(VoiceTurnEnded(turn_id=turn.id))

    async def _upload_input(self, turn: TurnRef, uploader: TurnInputUploader) -> None:
        try:
            async with self._audio_output.duck_while_listening():
                await uploader.run()
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - report the upload failure on the control loop
            self._signals.put_nowait(_InputUploadFailed(turn, error))

    async def _stop_upload(self) -> None:
        task, self._upload = self._upload, None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _pump_activations(self, source: ActivationSource) -> None:
        async for activation in source.activations():
            self._signals.put_nowait(_ActivationReceived(activation))

    async def _pump_backend_events(self) -> None:
        async for event in self._backend.events():
            if isinstance(event, backend.SessionClosed):
                logger.info("The backend closed the voice session: %s", event.reason)
                return
            self._signals.put_nowait(_BackendEventReceived(event))
        raise BackendStreamEndedError("The backend event stream ended unexpectedly")

    async def _pump_backend_audio(self) -> None:
        async for audio in self._backend.output_audio():
            await self._playback.accept(audio)
        raise BackendStreamEndedError("The backend audio stream ended unexpectedly")

    async def _pump_barge_in(self, signals: AsyncIterator[BargeInSignal]) -> None:
        async for signal in signals:
            self._signals.put_nowait(_BargeInDetected(signal))

    def _supervise(
        self,
        description: str,
        pump: Coroutine[None, None, None],
        *,
        ends_session: bool = True,
    ) -> None:
        self._spawn(
            self._run_pump(description, pump, ends_session=ends_session),
            name=f"voice-{description.lower().replace(' ', '-')}",
        )

    async def _run_pump(
        self,
        description: str,
        pump: Coroutine[None, None, None],
        *,
        ends_session: bool,
    ) -> None:
        try:
            await pump
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - transport the original error to run()
            logger.error("The %s failed", description)
            self._signals.put_nowait(_StopRequested(error))
            return
        if ends_session:
            logger.info("The %s ended; stopping the voice session", description)
            self._signals.put_nowait(_StopRequested())

    def _spawn(
        self, coroutine: Coroutine[None, None, None], *, name: str
    ) -> asyncio.Task[None]:
        task = asyncio.create_task(coroutine, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _shutdown(self, failure: BaseException | None) -> None:
        if self._stopped:
            return
        self._stopped = True
        await _attempt_each(
            ("stop the session's tasks", self._cancel_tasks),
            ("release the active turn", lambda: self._release_active_turn(failure)),
            ("stop the lifecycle observers", self._stop_observers),
            ("stop playback", self._playback.stop),
            *(
                (f"stop {name}", microphone.stop)
                for name, microphone in self._microphones.items()
            ),
        )

    async def _cancel_tasks(self) -> None:
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _stop_observers(self) -> None:
        self._publish(SessionStopped())
        await self._lifecycle.aclose()

    def _publish(self, event: VoiceLifecycleEvent) -> None:
        self._lifecycle.publish(event)

    @property
    def _active_turn(self) -> TurnRef | None:
        if isinstance(self._state, _Ready):
            return None
        return self._state.turn

    def _state_turn_id(self) -> object:
        turn = self._active_turn
        return None if turn is None else turn.id


async def _attempt_each(*steps: tuple[str, Callable[[], Awaitable[None]]]) -> None:
    """Run every cleanup step, even after an earlier one failed."""
    for description, step in steps:
        try:
            await step()
        except Exception:
            # Each device has its own teardown errors; release the remaining devices.
            logger.exception("Could not %s", description)


def _microphone_buffers(
    audio_input: BufferedAudioInput | dict[str, BufferedAudioInput],
    audio_format: AudioFormat,
) -> dict[str, BufferedAudioInput]:
    microphones = (
        {"local": audio_input}
        if isinstance(audio_input, BufferedAudioInput)
        else audio_input
    )
    if not microphones:
        raise ValueError("Voice capture needs at least one microphone")
    for microphone in microphones.values():
        if microphone.format != audio_format:
            raise ValueError(
                "Audio input format does not match the negotiated backend format"
            )
    return microphones


@dataclass(frozen=True, slots=True)
class _Ready:
    pass


@dataclass(frozen=True, slots=True)
class _Capturing:
    """The user holds the floor and their audio streams to the backend."""

    turn: TurnRef
    speech_detected: bool = False
    follow_up: bool = False


@dataclass(frozen=True, slots=True)
class _WaitingForAssistant:
    turn: TurnRef


@dataclass(frozen=True, slots=True)
class _Playing:
    turn: TurnRef


type _TurnState = _Ready | _Capturing | _WaitingForAssistant | _Playing


@dataclass(frozen=True, slots=True)
class _ActivationReceived:
    activation: Activation


@dataclass(frozen=True, slots=True)
class _BackendEventReceived:
    event: BackendEvent


@dataclass(frozen=True, slots=True)
class _BargeInDetected:
    signal: BargeInSignal


@dataclass(frozen=True, slots=True)
class _InputUploadFailed:
    turn: TurnRef
    error: Exception


@dataclass(frozen=True, slots=True)
class _StopRequested:
    error: Exception | None = None


type _Signal = (
    _ActivationReceived
    | _BackendEventReceived
    | _BargeInDetected
    | _InputUploadFailed
    | PlaybackSignal
    | _StopRequested
)
