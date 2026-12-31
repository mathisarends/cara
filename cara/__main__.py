import argparse
import asyncio
import logging
from contextlib import suppress

from .agent import run_channels
from .composition import create_host


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m cara", description="Start Cara and listen for the wake word."
    )
    parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    with suppress(KeyboardInterrupt):
        asyncio.run(run_channels(create_host()))


if __name__ == "__main__":
    main()
