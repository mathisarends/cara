import array
import asyncio
import logging
import sys

from cara.audio.ports import AudioOutput
from cara.audio.volume import VolumeControl, clamp_volume
from cara.extensions.local_audio.session import PortAudioSession, pyaudio

logger = logging.getLogger(__name__)

_DEFAULT_TRAILING_SILENCE_SECONDS = 0.2
_FULL_VOLUME = 100
_BYTES_PER_SAMPLE = 2


class LocalAudioOutput(AudioOutput, VolumeControl):
    """Streams raw PCM chunks through a local PortAudio output."""

    def __init__(
        self,
        *,
        trailing_silence_seconds: float = _DEFAULT_TRAILING_SILENCE_SECONDS,
        session: PortAudioSession | None = None,
        device_index: int | None = None,
    ) -> None:
        if trailing_silence_seconds < 0:
            raise ValueError("trailing_silence_seconds must not be negative.")
        self._trailing_silence_seconds = trailing_silence_seconds
        self._device_index = device_index
        self._session = PortAudioSession() if session is None else session
        self._owns_session = session is None
        self._stream: pyaudio.Stream | None = None
        self._sample_rate: int | None = None
        self._channels: int | None = None
        self._volume = _FULL_VOLUME
        self._writing = False

    @property
    def is_playing(self) -> bool:
        return self._writing

    async def start(self, *, sample_rate: int, channels: int) -> None:
        if sample_rate <= 0:
            raise ValueError("sample_rate must be positive")
        if channels <= 0:
            raise ValueError("channels must be positive")
        if (
            self._stream is not None
            and self._sample_rate == sample_rate
            and self._channels == channels
        ):
            return
        self._close_stream()
        self._stream = self._session.open_stream(
            format=pyaudio.paInt16,
            channels=channels,
            rate=sample_rate,
            output=True,
            output_device_index=self._device_index,
        )
        self._sample_rate = sample_rate
        self._channels = channels

    async def stop(self) -> None:
        await self.clear_buffer()
        self._close_stream()
        if self._owns_session:
            self._session.close()

    async def play_chunk(self, chunk: bytes) -> None:
        if self._stream is None or self._sample_rate is None or self._channels is None:
            raise RuntimeError("Audio output is not active.")
        self._writing = True
        try:
            # A PortAudio write occupies its worker until the hardware accepts
            # it. Bound that interval so barge-in can drop the rest of a large
            # synthesis packet and teardown cannot race an outstanding write.
            block_size = (
                max(1, self._sample_rate // 50) * self._channels * _BYTES_PER_SAMPLE
            )
            for offset in range(0, len(chunk), block_size):
                block = _apply_volume(chunk[offset : offset + block_size], self._volume)
                write = asyncio.create_task(
                    asyncio.to_thread(self._stream.write, block)
                )
                try:
                    await asyncio.shield(write)
                except asyncio.CancelledError:
                    await write
                    raise
        finally:
            self._writing = False

    async def wait_for_playout(self) -> None:
        if self._stream is not None:
            await asyncio.sleep(self._stream.get_output_latency())

    async def finish_response(self) -> None:
        if not self._trailing_silence_seconds or self._sample_rate is None:
            return
        channels = self._channels or 1
        silence_frames = round(self._sample_rate * self._trailing_silence_seconds)
        await self.play_chunk(bytes(silence_frames * channels * _BYTES_PER_SAMPLE))

    async def clear_buffer(self) -> None:
        self._writing = False

    async def get_volume(self) -> int:
        return self._volume

    async def set_volume(self, volume: int) -> None:
        self._volume = clamp_volume(volume)

    def _close_stream(self) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return
        stream.stop_stream()
        stream.close()


def _apply_volume(chunk: bytes, volume: int) -> bytes:
    if volume >= _FULL_VOLUME:
        return chunk
    gain = volume / _FULL_VOLUME
    samples = array.array("h")
    samples.frombytes(chunk)
    if sys.byteorder == "big":
        samples.byteswap()
    for index, sample in enumerate(samples):
        samples[index] = max(-32768, min(32767, round(sample * gain)))
    if sys.byteorder == "big":
        samples.byteswap()
    return samples.tobytes()
