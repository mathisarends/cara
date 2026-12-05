from typing import TYPE_CHECKING

from .settings import CameraSettings

if TYPE_CHECKING:
    from .plugin import Camera, CameraRecording

__all__ = ["Camera", "CameraRecording", "CameraSettings"]


def __getattr__(name: str) -> object:
    # The plugins need OpenCV from the "camera" extra; cara.yml loads the
    # settings without it.
    match name:
        case "Camera":
            from .plugin import Camera

            return Camera
        case "CameraRecording":
            from .plugin import CameraRecording

            return CameraRecording
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
