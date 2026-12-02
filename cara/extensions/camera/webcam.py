import sys

import cv2

from cara.extensions.camera.frames import Frame
from cara.extensions.camera.settings import CameraSettings

# Webcams adjust exposure and white balance over their first frames.
_WARMUP_FRAMES = 15


class CameraUnavailableError(RuntimeError):
    pass


class CameraStream:
    """An open camera that delivers its frames as they arrive until closed."""

    def __init__(self, capture: cv2.VideoCapture, device: int) -> None:
        self._capture = capture
        self._device = device

    def read(self) -> Frame:
        """Block until the camera delivers its next frame."""
        delivered, frame = self._capture.read()
        if not delivered:
            raise CameraUnavailableError(
                f"Camera {self._device} stopped delivering pictures"
            )
        return frame

    def settle(self) -> None:
        """Skip the frames the camera takes to adjust to the light."""
        delivered_any = False
        for _ in range(_WARMUP_FRAMES):
            delivered, _frame = self._capture.read()
            delivered_any = delivered_any or delivered
        if not delivered_any:
            raise CameraUnavailableError(f"Camera {self._device} delivered no picture")

    def close(self) -> None:
        self._capture.release()


class Webcam:
    """Open the camera only while it is needed, so it stays off in between."""

    def __init__(self, settings: CameraSettings) -> None:
        self._settings = settings

    def capture(self) -> Frame:
        """Block until the camera delivers a settled frame."""
        stream = self.open()
        try:
            return stream.read()
        finally:
            stream.close()

    def open(self) -> CameraStream:
        """Block until the camera runs and has adjusted to the light."""
        # Setting the resolution after opening reconfigures the camera once
        # per property, which doubles the time a photo takes.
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
    # Media Foundation, OpenCV's default on Windows, fails to open some webcams.
    if sys.platform == "win32":
        return cv2.CAP_DSHOW
    return cv2.CAP_ANY
