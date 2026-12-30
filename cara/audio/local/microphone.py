import asyncio
import logging
from collections.abc import AsyncIterator

from cara.audio import AudioInput

from .hardware import Direction, HardwareTracker, track_hardware
from .portaudio import PortAudio, pyaudio

logger = logging.getLogger(__name__)

_INPUT_OVERFLOW_ERRNOS = (-9988, -9983)


class LocalMicrophone(AudioInput):
    def __init__(
        self,
        device_index: int | None = None,
        *,
        sample_rate: int = 16_000,
        channels: int = 1,
        frames_per_chunk: int = 1_280,
        port_audio: PortAudio | None = None,
        hardware_tracker: HardwareTracker | None = None,
    ) -> None:
        _require_positive("sample_rate", sample_rate)
        _require_positive("channels", channels)
        _require_positive("frames_per_chunk", frames_per_chunk)
        self._sample_rate = sample_rate
        self._device_index = device_index
        self._channels = channels
        self._frames_per_chunk = frames_per_chunk
        self._port_audio = PortAudio() if port_audio is None else port_audio
        if hardware_tracker is None:
            hardware_tracker = track_hardware(device_index, Direction.INPUT)
        self._hardware_tracker = hardware_tracker
        self._stream: pyaudio.Stream | None = None
        self._active = False

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    @property
    def channels(self) -> int:
        return self._channels

    @property
    def frames_per_chunk(self) -> int:
        return self._frames_per_chunk

    @property
    def is_active(self) -> bool:
        return self._active

    async def device_name(self) -> str | None:
        return await asyncio.to_thread(self._hardware_tracker.device_name)

    async def start(self) -> None:
        if self._active:
            return
        self._stream = self._open()
        self._active = True

    async def stop(self) -> None:
        if not self._active:
            return
        self._active = False
        stream, self._stream = self._stream, None
        if stream is not None:
            if stream.is_active():
                stream.stop_stream()
            stream.close()
        self._port_audio.close()

    async def stream_chunks(self) -> AsyncIterator[bytes]:
        if not self._active:
            raise RuntimeError("Audio input is not active.")
        while self._active:
            yield await asyncio.to_thread(self._read_chunk)

    def _read_chunk(self) -> bytes:
        if self._hardware_tracker.has_moved_since_last_check():
            self._follow_hardware()
        stream = self._stream
        if stream is None:
            raise RuntimeError("Audio input is not active.")
        try:
            return stream.read(self._frames_per_chunk, exception_on_overflow=False)
        except OSError as error:
            if error.errno in _INPUT_OVERFLOW_ERRNOS:
                logger.warning("Audio input overflow - reopening stream.")
            elif self._hardware_tracker.wait_until_moved():
                logger.info("The microphone went away; opening the new default.")
            else:
                raise
            self._reopen()
            reopened_stream = self._stream
            if reopened_stream is None:
                raise RuntimeError("Audio input could not be reopened.") from error
            return reopened_stream.read(
                self._frames_per_chunk, exception_on_overflow=False
            )

    def _open(self) -> pyaudio.Stream:
        return self._hardware_tracker.open(
            lambda: self._port_audio.open_stream(
                rate=self._sample_rate,
                channels=self._channels,
                format=pyaudio.paInt16,
                input=True,
                input_device_index=self._device_index,
                frames_per_buffer=self._frames_per_chunk,
            )
        )

    def _follow_hardware(self) -> None:
        previous = self._stream
        if previous is None:
            return
        try:
            replacement = self._open()
        except OSError:
            logger.warning(
                "Cannot open the new default microphone yet; keeping the previous one.",
                exc_info=True,
            )
            return
        if not self._active:
            replacement.close()
            return
        self._stream = replacement
        previous.close()
        logger.info("Listening through the system's new default microphone.")

    def _reopen(self) -> None:
        stream = self._stream
        if stream is not None:
            stream.close()
        self._stream = self._open()


def _require_positive(name: str, value: int) -> None:
    if value <= 0:
        raise ValueError(f"{name} must be positive")
