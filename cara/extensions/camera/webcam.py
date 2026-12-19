import sys

import cv2

from .frames import Frame
from .settings import CameraSettings

_EXPOSURE_WARMUP_FRAMES = 15


class CameraUnavailableError(RuntimeError):
    pass


class CameraStream:
    def __init__(self, capture: cv2.VideoCapture, device: int) -> None:
        self._capture = capture
        self._device = device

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
        self._capture.release()


class Webcam:
    def __init__(self, settings: CameraSettings) -> None:
        self._settings = settings

    def capture(self) -> Frame:
        stream = self.open()
        try:
            return stream.read()
        finally:
            stream.close()

    def open(self) -> CameraStream:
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
        stream = CameraStream(capture, self._settings.device)
        try:
            stream.settle()
        except CameraUnavailableError:
            stream.close()
            raise
        return stream


def _backend() -> int:
    if sys.platform == "win32":
        return cv2.CAP_DSHOW
    return cv2.CAP_ANY
