import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from time import monotonic
from types import TracebackType
from typing import Self

from sonosify import (
    AudioClip,
    AudioClipOptions,
    AudioClipStream,
    ClipLEDBehavior,
    ClipPriority,
    ClipStatus,
    ClipType,
    SonosClient,
    streaming_wav_header,
)

from cara.audio import Speaker, VolumeControl

from .settings import SonosSettings

logger = logging.getLogger(__name__)

_CLIP_APP_ID = "cara"
_CLIP_NAME = "Cara"
_BYTES_PER_SAMPLE = 2
_MIN_CLIP_DURATION_SECONDS = 1.5
_MAX_CLIP_VOLUME = 100
# Sonos restores playback on expiry even if Cara disconnects mid-turn.
_DUCK_EXPIRY_SECONDS = 12
# Sonos cuts off a clip whose stream stops growing, as it does while the model
# still works on the answer after an acknowledgement. Silence keeps this
# much audio ahead of playout, which is also the most it delays late speech.
_GAP_FILL_LEAD_SECONDS = 0.3
_GAP_FILL_INTERVAL_SECONDS = 0.1


class SonosSpeaker(Speaker, VolumeControl):
    """A Sonos speaker, which plays speech as a single growing audio clip.

    Entering connects to the speaker at ``settings.ip_address``. Pass
    ``sonos_client`` to speak through a connection the caller keeps open.
    """

    def __init__(
        self, settings: SonosSettings, sonos_client: SonosClient | None = None
    ) -> None:
        self._settings = settings
        self._sonos_client = sonos_client
        self._connection = AsyncExitStack()
        self._sample_rate: int | None = None
        self._channels: int | None = None
        self._stream: AudioClipStream | None = None
        self._pcm_bytes = 0
        self._active = False
        self._playback_task: asyncio.Task[None] | None = None
        self._gap_filling: asyncio.Task[None] | None = None

    async def __aenter__(self) -> Self:
        if self._sonos_client is None:
            # A Sonos client cannot reconnect once closed, so each time the
            # speaker is entered it gets a new one.
            sonos_client = SonosClient(self._settings.ip_address)
            await self._connection.enter_async_context(sonos_client)
            self._sonos_client = sonos_client
            self._connection.callback(self._forget_client)
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        await self.stop()
        await self._connection.aclose()

    @property
    def settings(self) -> SonosSettings:
        return self._settings

    @property
    def is_playing(self) -> bool:
        return self._stream is not None

    @asynccontextmanager
    async def duck_while_listening(self) -> AsyncGenerator[None]:
        finished = asyncio.Event()
        # Capture can start while the speaker acknowledges the first command.
        ducking = asyncio.create_task(self._maintain_ducking(finished))
        try:
            yield
        finally:
            finished.set()
            await ducking

    async def _maintain_ducking(self, finished: asyncio.Event) -> None:
        if finished.is_set():
            return
        try:
            while not finished.is_set():
                try:
                    await self._client.duck(duration_millis=_DUCK_EXPIRY_SECONDS * 1000)
                except Exception:
                    logger.exception("Could not duck Sonos playback while listening.")
                try:
                    await asyncio.wait_for(
                        finished.wait(), timeout=_DUCK_EXPIRY_SECONDS / 2
                    )
                except TimeoutError:
                    continue
        finally:
            try:
                await self._client.unduck()
            except Exception:
                logger.exception("Could not release Sonos playback ducking.")

    async def start(self, *, sample_rate: int, channels: int) -> None:
        if sample_rate <= 0:
            raise ValueError("sample_rate must be positive")
        if channels <= 0:
            raise ValueError("channels must be positive")

        await self.clear_buffer()
        client = self._client
        frame_size = channels * _BYTES_PER_SAMPLE
        prebuffer_seconds = self._settings.clip_prebuffer_seconds
        volume = await self._clip_volume(client)
        options = AudioClipOptions(
            app_id=_CLIP_APP_ID,
            name=_CLIP_NAME,
            volume=volume,
            priority=ClipPriority.HIGH,
            clip_type=ClipType.CUSTOM,
            led_behavior=ClipLEDBehavior.WHITE_LED_QUICK_BREATHING,
        )
        stream = await client.stream_audio_clip(
            local_host=self._settings.local_host,
            options=options,
            prebuffer_bytes=round(prebuffer_seconds * sample_rate) * frame_size,
        )
        self._sample_rate = sample_rate
        self._channels = channels
        self._pcm_bytes = 0
        self._stream = stream
        self._active = True
        await stream.write(
            streaming_wav_header(sample_rate, channels, _BYTES_PER_SAMPLE)
        )
        gap_filling = self._fill_gaps(stream, sample_rate, frame_size)
        self._gap_filling = asyncio.create_task(gap_filling)

    async def stop(self) -> None:
        if not self._active:
            return
        await self.clear_buffer()
        self._active = False

    async def play_chunk(self, chunk: bytes) -> None:
        if not self._active or self._stream is None:
            raise RuntimeError("Audio output is not active.")
        self._pcm_bytes += len(chunk)
        await self._stream.write(chunk)

    async def wait_for_playout(self) -> None:
        if self._stream is not None:
            await self._stream.wait_until_fetched()

    async def finish_response(self) -> None:
        stream = self._stream
        if not self._active or stream is None:
            return
        if self._pcm_bytes == 0:
            await self.clear_buffer()
            return

        # The stream ends here, so nothing may write to it from now on.
        await self._stop_gap_filling()
        if self._stream is not stream:
            # Cleared while the filler stopped, which already aborted the clip.
            stream.close()
            return
        await self._pad_to_minimum_duration(stream)
        await stream.end()
        result = await self._wait_for_clip(stream)
        if result.status is ClipStatus.DONE:
            return
        raise RuntimeError(
            "Sonos audio clip was not played: "
            f"fetched={stream.fetched} "
            f"result={result.model_dump(exclude_none=True)!r}"
        )

    async def clear_buffer(self) -> None:
        await self._stop_gap_filling()
        self._pcm_bytes = 0
        stream, self._stream = self._stream, None
        if stream is not None:
            await self._abort_stream(stream)

        task, self._playback_task = self._playback_task, None
        current = asyncio.current_task()
        if task is not None and task is not current and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def get_volume(self) -> int:
        return await self._client.get_volume()

    async def set_volume(self, volume: int) -> None:
        await self._client.set_volume(volume)

    async def play_music(self) -> None:
        await self._client.play()

    async def pause_music(self) -> None:
        await self._client.pause()

    async def stop_music(self) -> None:
        await self._client.stop()

    async def next_track(self) -> None:
        await self._client.next()

    @property
    def _client(self) -> SonosClient:
        if self._sonos_client is None:
            raise RuntimeError("Sonos speaker is not connected.")
        return self._sonos_client

    def _forget_client(self) -> None:
        self._sonos_client = None

    async def _pad_to_minimum_duration(self, stream: AudioClipStream) -> None:
        """Sonos discards clips that are shorter than roughly a second."""
        if self._sample_rate is None or self._channels is None:
            raise RuntimeError("Audio output format is not configured.")
        frame_size = self._channels * _BYTES_PER_SAMPLE
        minimum = round(_MIN_CLIP_DURATION_SECONDS * self._sample_rate) * frame_size
        if self._pcm_bytes >= minimum:
            return
        await stream.write(bytes(minimum - self._pcm_bytes))
        self._pcm_bytes = minimum

    async def _fill_gaps(
        self, stream: AudioClipStream, sample_rate: int, frame_size: int
    ) -> None:
        """Write silence whenever the audio written so far is about to play out.

        Playout starts when Sonos fetches the stream and then runs through the
        written audio in real time.
        """
        bytes_per_second = sample_rate * frame_size
        try:
            await stream.wait_until_fetched()
            playout_started = monotonic()
            while True:
                await asyncio.sleep(_GAP_FILL_INTERVAL_SECONDS)
                written_seconds = self._pcm_bytes / bytes_per_second
                ahead = playout_started + written_seconds - monotonic()
                if ahead >= _GAP_FILL_LEAD_SECONDS:
                    continue
                missing_seconds = _GAP_FILL_LEAD_SECONDS - max(ahead, 0.0)
                frames = round(missing_seconds * sample_rate)
                silence = bytes(frames * frame_size)
                self._pcm_bytes += len(silence)
                await stream.write(silence)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Without the filler a long pause may cut the clip off, nothing worse.
            logger.exception("Could not fill a gap in the Sonos audio clip stream.")

    async def _stop_gap_filling(self) -> None:
        task, self._gap_filling = self._gap_filling, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _wait_for_clip(self, stream: AudioClipStream) -> AudioClip:
        self._playback_task = asyncio.current_task()
        try:
            return await stream.wait_until_finished()
        except asyncio.CancelledError:
            # This task is itself being cancelled, so aborting the stream must
            # be shielded or the cancel command would never go out.
            await asyncio.shield(self._abort_stream(stream))
            raise
        finally:
            if self._stream is stream:
                self._stream = None
            self._playback_task = None
            stream.close()

    async def _abort_stream(self, stream: AudioClipStream) -> None:
        try:
            await stream.abort()
        except Exception:
            logger.exception("Could not abort Sonos audio clip stream.")

    async def _clip_volume(self, client: SonosClient) -> int | None:
        """Raise the clip above whatever the speaker is currently set to."""
        boost = self._settings.clip_volume_boost
        if boost == 0:
            return None
        return min(await client.get_volume() + boost, _MAX_CLIP_VOLUME)
