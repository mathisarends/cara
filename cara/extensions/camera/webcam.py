import sys
import threading

import cv2

from .frames import Frame
from .settings import CameraSettings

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
    def __init__(self, settings: CameraSettings) -> None:
        self._settings = settings
        self._lease = threading.Lock()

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


def _backend() -> int:
    if sys.platform == "win32":
        return cv2.CAP_DSHOW
    return cv2.CAP_ANY
