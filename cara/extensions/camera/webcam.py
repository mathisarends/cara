import asyncio
import sys
import threading
from collections.abc import AsyncGenerator, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing

import cv2

from .frames import Frame, encode_jpeg, fit
from .settings import WebcamSettings

_EXPOSURE_WARMUP_FRAMES = 15


class CameraUnavailableError(RuntimeError):
    pass


class CameraStream:
    def __init__(
        self, capture: cv2.VideoCapture, device: int, lease: threading.Lock
    ) -> None:
        self._capture = capture
        self._device = device
        self._lease = lease

    def read(self) -> Frame:
        delivered, frame = self._capture.read()
        if not delivered:
            raise CameraUnavailableError(
                f"Camera {self._device} stopped delivering pictures"
            )
        return frame

    def settle(self) -> None:
        delivered_any = False
        for _ in range(_EXPOSURE_WARMUP_FRAMES):
            delivered, _frame = self._capture.read()
            delivered_any = delivered_any or delivered
        if not delivered_any:
            raise CameraUnavailableError(f"Camera {self._device} delivered no picture")

    def close(self) -> None:
        try:
            self._capture.release()
        finally:
            self._lease.release()


class Webcam:
    def __init__(self, settings: WebcamSettings) -> None:
        self._settings = settings
        self._lease = threading.Lock()

    async def jpeg_frames(self) -> AsyncGenerator[bytes]:
        async with aclosing(self.live_frames()) as frames:
            async for pixels in frames:
                yield await asyncio.to_thread(_preview, pixels)

    async def live_frames(self) -> AsyncGenerator[Frame]:
        loop = asyncio.get_running_loop()
        reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="webcam")
        frames = self._frames()
        try:
            while True:
                yield await loop.run_in_executor(reader, next, frames)
        finally:
            closing = loop.run_in_executor(reader, frames.close)
            reader.shutdown(wait=False)
            await closing

    def capture(self) -> Frame:
        stream = self.open()
        try:
            return stream.read()
        finally:
            stream.close()

    def open(self) -> CameraStream:
        if not self._lease.acquire(blocking=False):
            raise CameraUnavailableError("The camera is already in use")
        try:
            return self._open()
        except BaseException:
            self._lease.release()
            raise

    def _frames(self) -> Generator[Frame]:
        stream = self.open()
        try:
            while True:
                yield stream.read()
        finally:
            stream.close()

    def _open(self) -> CameraStream:
        resolution = [
            cv2.CAP_PROP_FRAME_WIDTH,
            self._settings.width,
            cv2.CAP_PROP_FRAME_HEIGHT,
            self._settings.height,
        ]
        capture = cv2.VideoCapture(self._settings.device, _backend(), resolution)
        if not capture.isOpened():
            capture.release()
            raise CameraUnavailableError(
                f"Camera {self._settings.device} is not connected or in use"
            )
        stream = CameraStream(capture, self._settings.device, self._lease)
        try:
            stream.settle()
        except BaseException:
            capture.release()
            raise
        return stream


def _preview(pixels: Frame) -> bytes:
    preview = fit(pixels, 800)
    return encode_jpeg(preview)


def _backend() -> int:
    if sys.platform == "win32":
        return cv2.CAP_DSHOW
    return cv2.CAP_ANY
