from typing import TYPE_CHECKING

from .settings import CameraSettings, WebcamSettings

if TYPE_CHECKING:
    from .plugin import Camera, CameraRecording
    from .webcam import Webcam

__all__ = ["Camera", "CameraRecording", "CameraSettings", "Webcam", "WebcamSettings"]


def __getattr__(name: str) -> object:
    match name:
        case "Webcam":
            from .webcam import Webcam

            return Webcam
        case "Camera":
            from .plugin import Camera

            return Camera
        case "CameraRecording":
            from .plugin import CameraRecording

            return CameraRecording
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
