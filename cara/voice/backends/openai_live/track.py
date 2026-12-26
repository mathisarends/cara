import asyncio
import logging
import time
from contextlib import aclosing
from fractions import Fraction

import av
import numpy as np
from aiortc import MediaStreamError, VideoStreamTrack

from cara.devices import VideoSource

logger = logging.getLogger(__name__)

_FRAME_INTERVAL_SECONDS = 0.1
_VIDEO_CLOCK = 90_000
_TIME_BASE = Fraction(1, _VIDEO_CLOCK)
_MAX_SIDE = 1280


class CameraFeed:
    def __init__(
        self, source: str, video_source: VideoSource[np.ndarray] | VideoSource[bytes]
    ) -> None:
        self.source = source
        self._available = asyncio.Event()
        self._latest: av.VideoFrame | None = None
        self._capture = asyncio.create_task(self._run(video_source))

    async def ready(self) -> None:
        await self._available.wait()
        if self._latest is None:
            raise MediaStreamError

    async def recv(self) -> av.VideoFrame:
        await self._available.wait()
        frame = self._latest
        if frame is None:
            raise MediaStreamError
        self._available.clear()
        return frame

    def stop(self) -> None:
        if not self._capture.cancelling():
            self._capture.cancel()
        self._end()

    async def finished(self) -> None:
        await asyncio.wait([self._capture])

    async def _run(
        self, video_source: VideoSource[np.ndarray] | VideoSource[bytes]
    ) -> None:
        try:
            async with aclosing(video_source.frames()) as frames:
                async for pixels in frames:
                    now = time.monotonic()
                    frame = await asyncio.to_thread(_video_frame, pixels)
                    self._latest = frame
                    self._available.set()
                    await asyncio.sleep(
                        now + _FRAME_INTERVAL_SECONDS - time.monotonic()
                    )
        except Exception:
            logger.exception("Live camera stopped delivering video")
        finally:
            self._end()

    def _end(self) -> None:
        self._latest = None
        self._available.set()


class CameraTrack(VideoStreamTrack):
    def __init__(self) -> None:
        super().__init__()
        self._started = time.monotonic()
        self._active = asyncio.Event()
        self._feed: CameraFeed | None = None

    def select(self, feed: CameraFeed | None) -> None:
        self._feed = feed
        if feed is None:
            self._active.clear()
        else:
            self._active.set()

    async def recv(self) -> av.VideoFrame:
        while self.readyState == "live":
            await self._active.wait()
            feed = self._feed
            if feed is None:
                continue
            try:
                frame = await feed.recv()
            except MediaStreamError:
                if feed is self._feed:
                    self.select(None)
                continue
            if feed is self._feed:
                frame.pts = round((time.monotonic() - self._started) * _VIDEO_CLOCK)
                frame.time_base = _TIME_BASE
                return frame
        raise MediaStreamError

    def stop(self) -> None:
        super().stop()
        if self._feed is not None:
            self._feed.stop()
        self._feed = None
        self._active.set()


def _video_frame(pixels: np.ndarray | bytes) -> av.VideoFrame:
    if isinstance(pixels, bytes):
        decoder = av.CodecContext.create("mjpeg", "r")
        packet = av.Packet(pixels)
        (image,) = decoder.decode(packet)
        if not isinstance(image, av.VideoFrame):
            raise ValueError("Expected a JPEG camera frame")
    else:
        image = av.VideoFrame.from_ndarray(pixels, format="bgr24")
    scale = min(1.0, _MAX_SIDE / max(image.width, image.height))
    width = max(2, int(image.width * scale) // 2 * 2)
    height = max(2, int(image.height * scale) // 2 * 2)
    return image.reformat(width=width, height=height, format="yuv420p")
