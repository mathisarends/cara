import asyncio
import io
import logging
import sys
from collections.abc import Sequence

from .agent import run_channels
from .composition import create_chat_host, create_host
from .extensions.chat import parse_chat_options, prepare_sandbox


def _run_agent() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        host = create_host()
        asyncio.run(run_channels(host))
    except KeyboardInterrupt:
        pass


def _run_chat(argv: Sequence[str]) -> None:
    """Chat with Cara in the terminal, in a directory seeded from her real one."""
    options = parse_chat_options(argv)
    # German text has to survive pipes as well as the console.
    for stream in (sys.stdin, sys.stdout):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    try:
        seeded = prepare_sandbox(options.source, options.home, reset=options.reset)
    except ValueError as error:
        sys.exit(str(error))
    if seeded:
        print(f"Seeded {options.home} from {options.source}")
    # Tool failures and warnings go to a log, so the terminal shows the conversation.
    log_path = options.home / "chat.log"
    logging.basicConfig(filename=log_path, encoding="utf-8", level=logging.INFO)
    try:
        host = create_chat_host(options)
        asyncio.run(run_channels(host))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    # python -m cara chat [options] talks in the terminal; otherwise Cara listens.
    if sys.argv[1:2] == ["chat"]:
        _run_chat(sys.argv[2:])
    else:
        _run_agent()
