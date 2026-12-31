import asyncio
from collections.abc import Callable

from cara.audio import AudioFormat, BufferedAudioInput
from cara.voice.activation import ActivationKind
from cara.voice.backend import TurnRef, VoiceBackend
from cara.voice.conversation_audio import ConversationAudio
from cara.voice.speech_detection import SileroVoiceActivityDetector

from .ducking import ConversationDucking
from .input_uploader import TurnInputUploader
from .signals import InputUploadFailed
from .speech_gate import SpeechGate

_PRE_ROLL_SECONDS = 0.16


class CaptureController:
    def __init__(
        self,
        backend: VoiceBackend,
        ducking: ConversationDucking,
        *,
        notify: Callable[[InputUploadFailed], None],
        max_echo_confidence: float,
    ) -> None:
        self._backend = backend
        self._ducking = ducking
        self._notify = notify
        self._max_echo_confidence = max_echo_confidence
        self._upload: asyncio.Task[None] | None = None
        self._detector: SileroVoiceActivityDetector | None = None

    async def start(
        self,
        turn: TurnRef,
        microphone: BufferedAudioInput,
        *,
        from_sequence: int | None = None,
        end_after: float | None = None,
        activation: ActivationKind,
        recording: ConversationAudio | None = None,
    ) -> None:
        reader = await microphone.open_reader(
            from_sequence=from_sequence,
            pre_roll_seconds=_PRE_ROLL_SECONDS,
        )
        on_input = None
        if recording is not None:
            on_input = recording.listen(
                microphone,
                from_sequence=from_sequence,
                max_echo_confidence=self._max_echo_confidence,
            )
        await self._ducking.speech()
        music = await self._ducking.music_playing()
        gate = None
        if music and microphone.format == AudioFormat():
            if self._detector is None:
                self._detector = SileroVoiceActivityDetector()
            wake = None
            if activation in (ActivationKind.WAKE_WORD, ActivationKind.BARGE_IN):
                wake = from_sequence
            gate = SpeechGate(self._detector, wake_sequence=wake)
        uploader = TurnInputUploader(
            self._backend,
            turn,
            reader,
            max_echo_confidence=self._max_echo_confidence,
            end_after=end_after,
            speech_gate=gate,
            on_input=on_input,
        )
        self._upload = asyncio.create_task(
            self._upload_input(turn, uploader),
            name=f"voice-input-{turn.id}",
        )

    async def stop(self) -> None:
        task, self._upload = self._upload, None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _upload_input(self, turn: TurnRef, uploader: TurnInputUploader) -> None:
        try:
            await uploader.run()
            await self._ducking.stop()
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - report the upload failure to the turn owner
            self._notify(InputUploadFailed(turn, error))
