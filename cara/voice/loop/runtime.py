import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace

from harnessed import PluginScope

from cara.agent import PromptActivation
from cara.audio import AudioFormat, AudioOutput, BufferedAudioInput
from cara.situation import RoomRouting
from cara.voice import backend
from cara.voice.activation import (
    Activation,
    ActivationKind,
    ActivationSource,
    ListenActivation,
)
from cara.voice.backend import (
    BackendEvent,
    BackendStreamEndedError,
    StartTurn,
    TurnAlreadyActiveError,
    TurnRef,
    VoiceBackend,
)
from cara.voice.conversation_audio import START_RECORDING, ConversationAudio
from cara.voice.hooks import (
    BargeInSignal,
    CollectVoiceInputs,
    RespondingActivation,
)
from cara.voice.lifecycle import (
    AssistantSpeechCompleted,
    AssistantSpeechStarted,
    AssistantTextStarted,
    AssistantToolCompleted,
    AssistantToolStarted,
    AssistantTurnStarted,
    LifecycleDispatcher,
    ListeningTimeoutWarning,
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

from .capture import CaptureController
from .ducking import ConversationDucking
from .playback import PlaybackController, PlaybackFinished, PlaybackStarted
from .prompt_delivery import PromptDelivery
from .signals import (
    ActivationReceived,
    BackendEventReceived,
    BargeInDetected,
    InputUploadFailed,
    ListenerMoved,
    Signal,
    StopRequested,
)
from .supervision import PumpSupervisor
from .turn_state import Capturing, Playing, Ready, TurnState, WaitingForAssistant

logger = logging.getLogger(__name__)


class VoiceRuntime:
    def __init__(
        self,
        *,
        backend: VoiceBackend,
        audio_input: BufferedAudioInput | dict[str, BufferedAudioInput],
        audio_output: AudioOutput,
        scope: PluginScope,
        max_echo_confidence: float = 0.5,
        room_routing: RoomRouting | None = None,
        speech_prebuffer_seconds: float | None = None,
    ) -> None:
        self._backend = backend
        self._microphones = _microphone_buffers(audio_input, backend.input_format)
        self._active_microphone = next(iter(self._microphones))
        self._allow_interruption = True
        self._answers_listener = False
        self._room_routing = room_routing
        self._signals: asyncio.Queue[Signal] = asyncio.Queue()
        if speech_prebuffer_seconds is None:
            speech_prebuffer_seconds = backend.speech_prebuffer_seconds
        self._ducking = ConversationDucking(audio_output)
        self._playback = PlaybackController(
            audio_output,
            ducking=self._ducking,
            audio_format=backend.output_format,
            notify=self._signals.put_nowait,
            prebuffer_seconds=speech_prebuffer_seconds,
        )
        self._capture = CaptureController(
            backend,
            self._ducking,
            notify=self._signals.put_nowait,
            max_echo_confidence=max_echo_confidence,
        )
        self._supervisor = PumpSupervisor(self._signals.put_nowait)
        self._scope = scope
        self._recording: ConversationAudio | None = None
        self._lifecycle = LifecycleDispatcher(self._dispatch_lifecycle)
        self._state: TurnState = Ready()
        self._prompt_delivery = PromptDelivery()
        self._started = False
        self._stopped = False
        self._finished = asyncio.Event()

    async def run(self) -> None:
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
        self._signals.put_nowait(StopRequested())
        await self._finished.wait()

    def follow(self, room_id: str) -> None:
        self._signals.put_nowait(ListenerMoved(room_id))

    async def _start(self) -> None:
        self._lifecycle.start()
        opening = VoiceOpening(self._playback, self._playback.observe_speech)
        await self._scope.dispatch(opening)
        for name, microphone in self._microphones.items():
            await microphone.start()
            self._supervisor.supervise(
                f"{name} microphone capture", microphone.wait_stopped()
            )
        self._publish(SessionStarted())
        inputs = CollectVoiceInputs()
        await self._scope.dispatch(inputs)
        for source in inputs.activations:
            self._supervisor.supervise(
                f"{type(source).__name__} activations",
                self._pump_activations(source),
            )
        self._supervisor.supervise("backend event stream", self._pump_backend_events())
        self._supervisor.supervise("backend audio stream", self._pump_backend_audio())
        for signals in inputs.interruptions:
            self._supervisor.supervise(
                "barge-in detection", self._pump_barge_in(signals()), ends_session=False
            )

    async def _run_control_loop(self) -> None:
        while True:
            signal = await self._signals.get()
            if isinstance(signal, StopRequested):
                if signal.error is not None:
                    raise signal.error
                return
            await self._on_signal(signal)
            while isinstance(self._state, Ready):
                prompt = self._prompt_delivery.next_prompt
                if prompt is None or not await self._start_prompted_turn(prompt):
                    break

    async def _on_signal(self, signal: Signal) -> None:
        match signal:
            case ActivationReceived(activation=activation):
                await self._on_activation(activation)
            case BackendEventReceived(event=event):
                await self._on_backend_event(event)
            case BargeInDetected(signal=barge_in):
                await self._on_barge_in(barge_in)
            case InputUploadFailed(turn=turn, error=error):
                await self._on_upload_failed(turn, error)
            case ListenerMoved(room_id=room_id):
                await self._on_listener_moved(room_id)
            case PlaybackStarted(turn=turn):
                self._on_playback_started(turn)
            case PlaybackFinished(turn=turn, error=error):
                await self._on_playback_finished(turn, error)

    async def _on_activation(self, activation: Activation) -> None:
        match activation:
            case PromptActivation():
                self._prompt_delivery.enqueue(activation)
            case ListenActivation():
                await self._on_listen_activation(activation)

    async def _on_listen_activation(self, activation: ListenActivation) -> None:
        if not self._allow_interruption and not isinstance(self._state, Ready):
            return
        if not activation.nearest and (
            isinstance(self._state, Ready)
            or activation.microphone != self._active_microphone
        ):
            logger.info("Leaving %s to a nearer microphone", activation.microphone)
            return
        if (
            activation.microphone is not None
            and activation.microphone != self._active_microphone
            and not isinstance(self._state, Ready)
        ):
            if not (
                isinstance(self._state, Capturing)
                and self._state.follow_up
                and not self._state.speech_detected
            ):
                return
            previous = self._state.turn
            await self._backend.interrupt(previous, None)
            await self._end_turn(previous)
        await self._handle_activation(activation)
        detection = activation.detection
        if detection is not None and (
            self._room_routing is None or not isinstance(self._state, Ready)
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
            case Ready():
                await self._start_turn(activation)
                return
            case WaitingForAssistant() | Playing() as responding:
                responding_activation = RespondingActivation(activation)
                signal = await self._scope.dispatch(responding_activation)
                if (
                    signal is None
                    and activation.kind is ActivationKind.WAKE_WORD
                    and activation.sequence is not None
                    and await self._ducking.music_playing()
                ):
                    signal = BargeInSignal(activation.sequence)
                if signal is not None:
                    await self._interrupt(responding.turn, signal)
                    return
        logger.info(
            "Ignoring the %s activation: voice turn %s is still active",
            activation.kind,
            self._state_turn_id(),
        )

    async def _start_prompted_turn(self, scheduled: PromptActivation) -> bool:
        microphones = (self._active_microphone,)
        if scheduled.room_id is not None or self._room_routing is not None:
            try:
                if self._room_routing is None:
                    raise ValueError("Room configuration was removed")
                microphones = await self._room_routing.select_room(scheduled.room_id)
            except Exception:
                logger.exception(
                    "Cannot deliver announcement to room %s", scheduled.room_id
                )
                self._prompt_delivery.reject_next()
                return True
        try:
            started = await self._backend.start_assistant_turn(
                scheduled.prompt,
                room_id=scheduled.room_id,
                follow_up=bool(microphones) and not scheduled.verbatim,
                verbatim=scheduled.verbatim,
            )
        except TurnAlreadyActiveError:
            logger.debug("Holding the assistant's prompt until the backend is free")
            return False
        self._prompt_delivery.started()
        self._finish_recording()
        self._answers_listener = False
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
            case WaitingForAssistant() | Playing() as responding:
                if await self._ducking.music_playing():
                    return
                await self._interrupt(responding.turn, signal)
            case _:
                logger.debug(
                    "Ignoring barge-in at sequence %d: the assistant is not responding",
                    signal.sequence,
                )

    async def _on_listener_moved(self, room_id: str) -> None:
        if self._room_routing is None or not self._answers_listener:
            return
        if not isinstance(self._state, WaitingForAssistant | Playing):
            return
        try:
            microphones = await self._room_routing.follow(room_id)
        except Exception:
            logger.exception("Cannot move the reply to room %s", room_id)
            return
        if microphones is None:
            return
        logger.info("The reply follows its listener to room %s", room_id)
        if microphones:
            self._active_microphone = microphones[0]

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
            activation=activation.kind,
        )

    async def _on_backend_event(self, event: BackendEvent) -> None:
        match event:
            case backend.TurnStarted(turn=turn) if isinstance(self._state, Ready):
                await self._begin_follow_up(turn)
            case backend.InputSpeechStarted(turn=turn):
                self._on_user_speech(turn)
            case backend.TranscriptCompleted(turn=turn):
                await self._on_transcript_completed(turn)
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
            case _:
                self._publish_progress(event)

    def _publish_progress(self, event: BackendEvent) -> None:
        match event:
            case backend.InputTimeoutWarning(turn=turn, expires_at=expires_at):
                self._publish(ListeningTimeoutWarning(turn.id, expires_at))
            case backend.ConversationStarted():
                self._publish(VoiceConversationStarted())
            case backend.ConversationEnded(reason=reason):
                if isinstance(self._state, Ready):
                    self._finish_recording()
                self._publish(VoiceConversationEnded(reason=reason))
            case backend.AssistantTextStarted(turn=turn):
                self._publish(AssistantTextStarted(turn_id=turn.id))
            case backend.AssistantToolStarted(turn=turn, name=name):
                self._publish(AssistantToolStarted(turn_id=turn.id, name=name))
            case backend.AssistantToolCompleted(turn=turn, name=name):
                self._publish(AssistantToolCompleted(turn_id=turn.id, name=name))

    async def _begin_follow_up(self, turn: TurnRef) -> None:
        if self._room_routing is not None:
            try:
                await self._room_routing.accept_microphone(self._active_microphone)
            except Exception:
                logger.exception("Cannot route the follow-up turn")
                await self._backend.interrupt(turn, None)
                return
        await self._begin_capture(turn, activation=ActivationKind.FOLLOW_UP)

    async def _begin_capture(
        self,
        turn: TurnRef,
        *,
        from_sequence: int | None = None,
        end_after: float | None = None,
        activation: ActivationKind,
    ) -> None:
        self._state = Capturing(turn, follow_up=activation is ActivationKind.FOLLOW_UP)
        self._answers_listener = True
        if activation is ActivationKind.WAKE_WORD:
            self._finish_recording()
            start_recording = self._scope.get(START_RECORDING)
            if start_recording is not None:
                self._recording = start_recording()
        await self._playback.select(turn, recording=self._recording)
        self._publish(UserTurnStarted(turn_id=turn.id))
        microphone = self._microphones[self._active_microphone]
        await self._capture.start(
            turn,
            microphone,
            from_sequence=from_sequence,
            end_after=end_after,
            activation=activation,
            recording=self._recording,
        )

    async def _on_transcript_completed(self, turn: TurnRef) -> None:
        capturing = self._state
        if not isinstance(capturing, Capturing) or capturing.turn != turn:
            logger.debug("Ignoring the transcript of inactive voice turn %s", turn.id)
            return
        await self._capture.stop()
        self._ducking.waiting()
        if not capturing.speech_detected:
            self._publish(UserSpeechStarted(turn_id=turn.id))
        self._publish(UserSpeechEnded(turn_id=turn.id))
        await self._await_assistant(turn)

    async def _await_assistant(self, turn: TurnRef) -> None:
        self._state = WaitingForAssistant(turn)
        await self._playback.select(turn)
        self._publish(AssistantTurnStarted(turn_id=turn.id))

    def _on_user_speech(self, turn: TurnRef) -> None:
        match self._state:
            case Capturing(speech_detected=False) as capturing if (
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
            case WaitingForAssistant() as waiting if waiting.turn == turn:
                self._state = Playing(turn)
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
        self._prompt_delivery.finish(delivered=True)
        follow_up_room = None
        if self._room_routing is not None and self._answers_listener:
            follow_up_room = self._room_routing.microphone_room(self._active_microphone)
        await self._backend.playback_completed(turn, follow_up_room=follow_up_room)

    async def _fail_turn(self, turn: TurnRef, error: Exception) -> None:
        self._publish(VoiceTurnFailed(turn_id=turn.id, message=str(error)))
        await self._backend.interrupt(turn, None)
        await self._end_turn(turn)

    async def _release_active_turn(self, failure: BaseException | None) -> None:
        turn = self._active_turn
        if turn is None:
            return
        await self._capture.stop()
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
        await self._capture.stop()
        await self._playback.release(turn)
        if isinstance(self._state, Playing):
            self._ducking.finish_playback()
        else:
            await self._ducking.stop()
        self._prompt_delivery.finish(delivered=False)
        self._state = Ready()
        logger.info("Voice turn %s ended", turn.id)
        self._publish(VoiceTurnEnded(turn_id=turn.id))

    async def _pump_activations(self, source: ActivationSource) -> None:
        async for activation in source.activations():
            self._signals.put_nowait(ActivationReceived(activation))

    async def _pump_backend_events(self) -> None:
        async for event in self._backend.events():
            if isinstance(event, backend.SessionClosed):
                logger.info("The backend closed the voice session: %s", event.reason)
                return
            self._signals.put_nowait(BackendEventReceived(event))
        raise BackendStreamEndedError("The backend event stream ended unexpectedly")

    async def _pump_backend_audio(self) -> None:
        async for audio in self._backend.output_audio():
            await self._playback.accept(audio)
        raise BackendStreamEndedError("The backend audio stream ended unexpectedly")

    async def _pump_barge_in(self, signals: AsyncIterator[BargeInSignal]) -> None:
        async for signal in signals:
            self._signals.put_nowait(BargeInDetected(signal))

    async def _shutdown(self, failure: BaseException | None) -> None:
        if self._stopped:
            return
        self._stopped = True
        stop_microphones = [
            (f"stop {name}", microphone.stop)
            for name, microphone in self._microphones.items()
        ]
        await _attempt_each(
            ("stop the session's tasks", self._supervisor.cancel),
            ("close prompt delivery", self._close_prompt_delivery),
            ("release the active turn", lambda: self._release_active_turn(failure)),
            ("stop capturing", self._capture.stop),
            ("stop the lifecycle observers", self._stop_observers),
            ("stop playback", self._playback.stop),
            ("restore background playback", self._ducking.stop),
            *stop_microphones,
        )

    async def _close_prompt_delivery(self) -> None:
        while not self._signals.empty():
            signal = self._signals.get_nowait()
            if isinstance(signal, ActivationReceived) and isinstance(
                signal.activation, PromptActivation
            ):
                self._prompt_delivery.enqueue(signal.activation)
        self._prompt_delivery.close()

    async def _stop_observers(self) -> None:
        self._finish_recording()
        self._publish(SessionStopped())
        await self._lifecycle.aclose()

    def _finish_recording(self) -> None:
        if self._recording is not None:
            self._recording.finish()
            self._recording = None

    async def _dispatch_lifecycle(self, event: VoiceLifecycleEvent) -> None:
        if isinstance(event, ListeningTimeoutWarning) and not self._still_listening(
            event
        ):
            return
        await self._scope.dispatch(event)

    def _still_listening(self, warning: ListeningTimeoutWarning) -> bool:
        return (
            isinstance(self._state, Capturing)
            and self._state.turn.id == warning.turn_id
            and not self._state.speech_detected
            and asyncio.get_running_loop().time() < warning.expires_at
        )

    def _publish(self, event: VoiceLifecycleEvent) -> None:
        self._lifecycle.publish(event)

    @property
    def _active_turn(self) -> TurnRef | None:
        if isinstance(self._state, Ready):
            return None
        return self._state.turn

    def _state_turn_id(self) -> object:
        turn = self._active_turn
        return None if turn is None else turn.id


async def _attempt_each(*steps: tuple[str, Callable[[], Awaitable[None]]]) -> None:
    for description, step in steps:
        try:
            await step()
        except Exception:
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
