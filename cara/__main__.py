import asyncio
import io
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from .agent import run_channels
from .composition import create_chat_host, create_host
from .extensions.chat import parse_chat_options, prepare_sandbox


def _run_agent() -> None:
    _configure_logging()
    try:
        host = create_host()
        asyncio.run(run_channels(host))
    except KeyboardInterrupt:
        pass


def _run_chat(argv: Sequence[str]) -> None:
    """Chat with Cara in the terminal, in a directory seeded from her real one."""
    options = parse_chat_options(argv)
    # German text has to survive pipes as well as the console.
    _use_utf8_for_pipes_too()
    try:
        seeded = prepare_sandbox(options.source, options.home, reset=options.reset)
    except ValueError as error:
        sys.exit(str(error))
    if seeded:
        print(f"Seeded {options.home} from {options.source}")
    # Tool failures and warnings go to a log, so the terminal shows the conversation.
    log_path = options.home / "chat.log"
    _configure_logging(log_path)
    try:
        host = create_chat_host(options)
        asyncio.run(run_channels(host))
    except KeyboardInterrupt:
        pass


def _use_utf8_for_pipes_too() -> None:
    for stream in (sys.stdin, sys.stdout):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")


_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_LOG_TIME_FORMAT = "%H:%M:%S"
# They log every HTTP request, which would bury what Cara hears, does and says.
_NOISY_REQUEST_LOGGERS = ("httpx", "httpx2")


def _configure_logging(log_path: Path | None = None) -> None:
    """Log to standard error, or to ``log_path`` when given."""
    logging.basicConfig(
        filename=log_path,
        encoding="utf-8",
        level=logging.INFO,
        format=_LOG_FORMAT,
        datefmt=_LOG_TIME_FORMAT,
    )
    for name in _NOISY_REQUEST_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


if __name__ == "__main__":
    # python -m cara chat [options] talks in the terminal; otherwise Cara listens.
    if sys.argv[1:2] == ["chat"]:
        _run_chat(sys.argv[2:])
    else:
        _run_agent()
