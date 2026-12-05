"""Run this device as one of Cara's nodes: its microphone and speaker join her.

    CARA_NODE_TOKEN=... uv run python -m cara.extensions.nodes ws://cara:8765 --name buero

The name and the token are the ones listed under ``nodes.tokens`` in Cara's
``cara.yml``. The node keeps reconnecting until it is stopped.
"""

import argparse
import asyncio
import logging
import os
import sys
from contextlib import AsyncExitStack

from cara.audio import AudioDevices, VolumeControl
from cara.extensions.echo_cancellation import (
    EchoCancellation,
    EchoCancellationSettings,
)
from cara.extensions.local_audio import (
    LocalMicrophone,
    LocalOutputFactory,
    LocalOutputSettings,
)

from .client import NodeClient, NodeDevices

_TOKEN_VARIABLE = "CARA_NODE_TOKEN"


def _main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m cara.extensions.nodes",
        description="Join this device's microphone and speaker to Cara.",
    )
    parser.add_argument("url", help="Cara's node hub, such as ws://cara:8765")
    parser.add_argument("--name", required=True, help="this node's name in cara.yml")
    parser.add_argument(
        "--input-device",
        type=int,
        help="PortAudio input device index; omit for the system default",
    )
    parser.add_argument(
        "--output-device",
        type=int,
        help="PortAudio output device index; omit for the system default",
    )
    arguments = parser.parse_args()
    token = os.environ.get(_TOKEN_VARIABLE)
    if not token:
        sys.exit(f"Set {_TOKEN_VARIABLE} to this node's token from cara.yml.")
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(_run(arguments, token))
    except KeyboardInterrupt:
        pass


async def _run(arguments: argparse.Namespace, token: str) -> None:
    async with AsyncExitStack() as resources:
        microphone_factory = LocalMicrophone(arguments.input_device)
        microphone = await microphone_factory.open(resources)
        output_settings = LocalOutputSettings(device_index=arguments.output_device)
        output_factory = LocalOutputFactory(output_settings)
        speaker = await output_factory.open(resources)
        # Only this device hears its own speaker, so the echo is cancelled
        # here before the audio leaves for Cara.
        echo_cancellation = EchoCancellation(EchoCancellationSettings())
        local_devices = AudioDevices(microphone, speaker)
        cancelled = echo_cancellation(local_devices)
        devices = NodeDevices(
            microphone=cancelled.input,
            speaker=cancelled.output,
            echo_presence=cancelled.echo_presence,
            volume_control=speaker if isinstance(speaker, VolumeControl) else None,
        )
        node_client = NodeClient(
            arguments.url, node_id=arguments.name, token=token, devices=devices
        )
        await node_client.run()


if __name__ == "__main__":
    _main()
