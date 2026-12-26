from collections.abc import Sequence
from contextlib import AsyncExitStack

from cara.audio import AudioDevices
from cara.devices import DeviceName
from cara.extensions.camera import CameraSettings
from cara.extensions.echo_cancellation import EchoCancellation, EchoCancellationSettings
from cara.extensions.local_audio import (
    LocalMicrophone,
    LocalOutputSettings,
    LocalSpeaker,
)
from cara.extensions.nodes import NodeClient, NodeDevices
from cara.extras import Extra, require_extra
from cara.video import VideoSource


async def run_node(
    url: str,
    *,
    node_id: str,
    token: str,
    cameras: Sequence[str],
    audio: bool,
    input_device: int | None,
    output_device: int | None,
) -> None:
    sources = _node_cameras(cameras)
    async with AsyncExitStack() as resources:
        if audio:
            microphone = LocalMicrophone(input_device)
            output_settings = LocalOutputSettings(device_index=output_device)
            speaker = LocalSpeaker(output_settings)
            await resources.enter_async_context(speaker)
            echo_settings = EchoCancellationSettings()
            echo_cancellation = EchoCancellation(echo_settings)
            local_devices = AudioDevices(microphone, speaker)
            cancelled = echo_cancellation(local_devices)
            devices = NodeDevices(
                microphone=cancelled.input,
                speaker=cancelled.output,
                echo_presence=cancelled.echo_presence,
                volume_control=speaker,
                cameras=sources,
            )
        else:
            devices = NodeDevices(cameras=sources)
        node_client = NodeClient(url, node_id=node_id, token=token, devices=devices)
        await node_client.run()


def _node_cameras(
    cameras: Sequence[str],
) -> dict[DeviceName, VideoSource[bytes]]:
    if not cameras:
        return {}
    require_extra(Extra.CAMERA, "--camera")
    from cara.extensions.camera import Webcam

    sources = {}
    indices: set[int] = set()
    for spec in cameras:
        name, _, value = spec.partition("=")
        index, _, description = value.partition(":")
        if not index.isdecimal():
            raise ValueError("--camera expects NAME=INDEX[:DESCRIPTION]")
        camera = CameraSettings(name=name, device=int(index), description=description)
        if name in sources or camera.device in indices:
            raise ValueError(f"Duplicate camera name or index in {spec!r}")
        indices.add(camera.device)
        webcam = Webcam(camera)
        sources[camera.name] = VideoSource(webcam.jpeg_frames, camera.description)
    return sources
