from cara.extensions.camera import Camera, CameraRecording, Recorder, Webcam

from .contribution import Contribution
from .core import Core


def camera(core: Core) -> Contribution:
    """Let Cara look through the camera during a conversation."""
    camera_settings = core.settings.camera
    webcam = Webcam(camera_settings)
    # A recording outlives the session that started it, so Cara can watch
    # beyond the end of a voice conversation.
    recorder = Recorder(webcam, camera_settings.max_recording_seconds)
    return Contribution(
        runtime=(CameraRecording(recorder),),
        conversation=(Camera(webcam, recorder),),
    )
