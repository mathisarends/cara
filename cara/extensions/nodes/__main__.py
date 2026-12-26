import argparse
import asyncio
import contextlib
import logging
import os
import sys

from cara.composition import run_node

_TOKEN_VARIABLE = "CARA_NODE_TOKEN"


def _main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m cara.extensions.nodes",
        description="Share this node's audio and selected cameras with Cara.",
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
    parser.add_argument(
        "--camera",
        action="append",
        default=[],
        metavar="NAME=INDEX[:DESCRIPTION]",
        help="Offer one camera for live video. Repeat to expose multiple views.",
    )
    parser.add_argument(
        "--no-audio", action="store_true", help="Run a camera-only node."
    )
    arguments = parser.parse_args()
    if arguments.no_audio and not arguments.camera:
        parser.error("--no-audio requires at least one --camera")
    token = os.environ.get(_TOKEN_VARIABLE)
    if not token:
        sys.exit(f"Set {_TOKEN_VARIABLE} to this node's token from cara.yml.")
    logging.basicConfig(level=logging.INFO)
    node = run_node(
        arguments.url,
        node_id=arguments.name,
        token=token,
        cameras=arguments.camera,
        audio=not arguments.no_audio,
        input_device=arguments.input_device,
        output_device=arguments.output_device,
    )
    with contextlib.suppress(KeyboardInterrupt):
        try:
            asyncio.run(node)
        except ValueError as error:
            parser.error(str(error))


if __name__ == "__main__":
    _main()
