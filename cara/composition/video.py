from dataclasses import dataclass
from functools import partial

from harnessed import Plugin

from cara.extensions.nodes import NodeHub, remote_cameras
from cara.extras import Extra, installed, require_extra
from cara.settings import CaraSettings
from cara.video import LiveCameras, VideoSource


@dataclass(frozen=True, slots=True)
class VideoDevices:
    cameras: LiveCameras
    recording: Plugin | None = None
    tools: Plugin | None = None


def build_video(settings: CaraSettings, node_hub: NodeHub) -> VideoDevices:
    cameras = LiveCameras(settings.rooms)
    live = settings.openai_live is not None and settings.openai_live.video
    if live:
        for node_id in settings.nodes.tokens:
            node_link = node_hub.link(node_id)
            inventory = partial(remote_cameras, node_link)
            cameras.register(node_id, inventory)

    camera = settings.camera
    if camera is None or not installed(Extra.CAMERA):
        if live and not settings.nodes.tokens:
            require_extra(Extra.CAMERA, "openai_live.video")
            raise ValueError("Live video needs a local camera or a camera node")
        return VideoDevices(cameras)

    from cara.extensions.camera import CameraRecording, Webcam

    recording = CameraRecording.create(camera)
    if live:
        local = {camera.name: VideoSource(recording.live_frames, camera.description)}
        for name, options in camera.additional.items():
            webcam = Webcam(options)
            local[name] = VideoSource(webcam.live_frames, options.description)
        cameras.register(settings.nodes.local_name, lambda: local)
    tools = recording.tools()
    return VideoDevices(cameras, recording, tools)
