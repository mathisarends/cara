import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager

from cara.audio import AudioOutput, BufferedAudioInput

from .input_uploader import TurnInputUploader
from .signals import InputUploadFailed
from .spoken import TurnRef, VoiceBackend

_PRE_ROLL_SECONDS = 0.16


class CaptureController:
    """Streams the capturing turn's microphone audio to the backend.

    The output stays ducked while the user speaks.
    """

    def __init__(
        self,
        backend: VoiceBackend,
        audio_output: AudioOutput,
        *,
        notify: Callable[[InputUploadFailed], None],
        max_echo_confidence: float,
    ) -> None:
        self._backend = backend
        self._audio_output = audio_output
        self._notify = notify
        self._max_echo_confidence = max_echo_confidence
        self._upload: asyncio.Task[None] | None = None
        self._user_speaking: asyncio.Event | None = None

    async def start(
        self,
        turn: TurnRef,
        microphone: BufferedAudioInput,
        *,
        from_sequence: int | None = None,
        end_after: float | None = None,
        follow_up: bool = False,
    ) -> None:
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
        # A follow-up turn opens the microphone before anyone speaks: keep the
        # music up until the user does.
        user_speaking = asyncio.Event()
        if not follow_up:
            user_speaking.set()
        self._user_speaking = user_speaking
        self._upload = asyncio.create_task(
            self._upload_input(turn, uploader, user_speaking),
            name=f"voice-input-{turn.id}",
        )

    def speech_detected(self) -> None:
        if self._user_speaking is not None:
            self._user_speaking.set()

    async def stop(self) -> None:
        self._user_speaking = None
        task, self._upload = self._upload, None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _upload_input(
        self,
        turn: TurnRef,
        uploader: TurnInputUploader,
        user_speaking: asyncio.Event,
    ) -> None:
        try:
            async with self._duck_once_speaking(user_speaking):
                await uploader.run()
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - report the upload failure to the turn owner
            self._notify(InputUploadFailed(turn, error))

    @asynccontextmanager
    async def _duck_once_speaking(
        self, user_speaking: asyncio.Event
    ) -> AsyncGenerator[None]:
        released = asyncio.Event()
        ducking = asyncio.create_task(self._duck_until(user_speaking, released))
        try:
            yield
        finally:
            released.set()
            user_speaking.set()
            await ducking

    async def _duck_until(
        self, user_speaking: asyncio.Event, released: asyncio.Event
    ) -> None:
        await user_speaking.wait()
        if released.is_set():
            return
        async with self._audio_output.duck_while_listening():
            await released.wait()
