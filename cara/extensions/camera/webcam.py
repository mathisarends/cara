import sys

import cv2

from cara.extensions.camera.frames import Frame
from cara.extensions.camera.settings import CameraSettings

# Webcams adjust exposure and white balance over their first frames.
_WARMUP_FRAMES = 15


class CameraUnavailableError(RuntimeError):
    pass


class Webcam:
    """Open the camera for one photo at a time, so it stays off in between."""

    def __init__(self, settings: CameraSettings) -> None:
        self._settings = settings

    def capture(self) -> Frame:
        """Block until the camera delivers a settled frame."""
        # Setting the resolution after opening reconfigures the camera once
        # per property, which doubles the time a photo takes.
        resolution = [
            cv2.CAP_PROP_FRAME_WIDTH,
            self._settings.width,
            cv2.CAP_PROP_FRAME_HEIGHT,
            self._settings.height,
        ]
        capture = cv2.VideoCapture(self._settings.device, _backend(), resolution)
        try:
            if not capture.isOpened():
                raise CameraUnavailableError(
                    f"Camera {self._settings.device} is not connected or in use"
                )
            frame: Frame | None = None
            for _ in range(_WARMUP_FRAMES):
                delivered, latest = capture.read()
                if delivered:
                    frame = latest
            if frame is None:
                raise CameraUnavailableError(
                    f"Camera {self._settings.device} delivered no picture"
                )
            return frame
        finally:
            capture.release()


def _backend() -> int:
    # Media Foundation, OpenCV's default on Windows, fails to open some webcams.
    if sys.platform == "win32":
        return cv2.CAP_DSHOW
    return cv2.CAP_ANY
