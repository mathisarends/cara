from collections.abc import Sequence
from contextlib import AsyncExitStack

from cara.audio import AudioDevices
from cara.audio.echo_cancellation import EchoCancellation, EchoCancellationSettings
from cara.audio.local import (
    LocalMicrophone,
    LocalOutputSettings,
    LocalSpeaker,
)
from cara.devices import DeviceName, VideoSource
from cara.devices.camera import CameraSettings
from cara.devices.nodes import NodeClient, NodeDevices
from cara.extras import Extra, require_extra


async def run_node(
    url: str,
    *,
    node_id: str,
    token: str,
    cameras: Sequence[str],
    audio: bool,
    input_device: int | str | None,
    output_device: int | str | None,
) -> None:
    sources = _node_cameras(cameras)
    async with AsyncExitStack() as resources:
        if audio:
            microphone = LocalMicrophone(input_device)
            output_settings = _output_settings(output_device)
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


def _output_settings(device: int | str | None) -> LocalOutputSettings:
    if isinstance(device, int):
        return LocalOutputSettings(device_index=device)
    return LocalOutputSettings(device=device)


def _node_cameras(
    cameras: Sequence[str],
) -> dict[DeviceName, VideoSource[bytes]]:
    if not cameras:
        return {}
    require_extra(Extra.CAMERA, "--camera")
    from cara.devices.camera import Webcam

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
