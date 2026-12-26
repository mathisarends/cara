import asyncio
import logging
import threading
import time
from collections.abc import Callable, Generator
from contextlib import closing
from fractions import Fraction

import av
import numpy as np
from aiortc import MediaStreamError, VideoStreamTrack

logger = logging.getLogger(__name__)

type VideoSource = Callable[[], Generator[np.ndarray]]

_FRAME_INTERVAL_SECONDS = 0.1
_VIDEO_CLOCK = 90_000
_TIME_BASE = Fraction(1, _VIDEO_CLOCK)
_MAX_SIDE = 1280


class CameraTrack(VideoStreamTrack):
    def __init__(self, video_source: VideoSource) -> None:
        super().__init__()
        self._stop_requested = threading.Event()
        self._available = asyncio.Event()
        self._latest: av.VideoFrame | None = None
        self._capture = asyncio.create_task(self._run(video_source))

    async def ready(self) -> None:
        await self._available.wait()
        if self.readyState != "live":
            raise MediaStreamError

    async def recv(self) -> av.VideoFrame:
        await self.ready()
        frame = self._latest
        if frame is None:
            raise MediaStreamError
        self._available.clear()
        return frame

    def stop(self) -> None:
        self._stop_requested.set()
        self._latest = None
        self._available.set()
        super().stop()

    async def finished(self) -> None:
        await asyncio.shield(self._capture)

    async def _run(self, video_source: VideoSource) -> None:
        loop = asyncio.get_running_loop()
        try:
            await asyncio.to_thread(self._read, video_source, loop)
        except Exception:
            logger.exception("Live camera stopped delivering video")
        finally:
            self.stop()

    def _read(self, video_source: VideoSource, loop: asyncio.AbstractEventLoop) -> None:
        if self._stop_requested.is_set():
            return
        started = time.monotonic()
        with closing(video_source()) as frames:
            for pixels in frames:
                if self._stop_requested.is_set():
                    break
                now = time.monotonic()
                frame = _video_frame(pixels, now - started)
                loop.call_soon_threadsafe(self._publish, frame)
                remaining = now + _FRAME_INTERVAL_SECONDS - time.monotonic()
                if self._stop_requested.wait(remaining):
                    break

    def _publish(self, frame: av.VideoFrame) -> None:
        if self.readyState == "live":
            self._latest = frame
            self._available.set()


def _video_frame(pixels: np.ndarray, seconds: float) -> av.VideoFrame:
    image = av.VideoFrame.from_ndarray(pixels, format="bgr24")
    scale = min(1.0, _MAX_SIDE / max(image.width, image.height))
    width = max(2, int(image.width * scale) // 2 * 2)
    height = max(2, int(image.height * scale) // 2 * 2)
    frame = image.reformat(width=width, height=height, format="yuv420p")
    frame.pts = round(seconds * _VIDEO_CLOCK)
    frame.time_base = _TIME_BASE
    return frame
