"""Dream now over recent threads: ``python -m cara.extensions.memory --hours 24``.

This run does not move the nightly checkpoint, so the next nightly dream still
covers the same threads; entries it already added are not added twice.
"""

import argparse
import asyncio
import logging
from datetime import datetime, timedelta
from pathlib import Path

from cara.llms import SwitchableModel
from cara.settings import load_settings
from cara.threads import CONVERSATIONS_DATABASE, ThreadStore

from .dreamer import Dreamer
from .notes import MemoryNotes


def _main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Consolidate recent threads into USER.md and MEMORY.md now. "
            "The next nightly dream still covers the same threads."
        )
    )
    parser.add_argument(
        "--hours", type=float, default=24.0, help="How far back to read threads."
    )
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_dream(arguments.hours))


async def _dream(hours: float) -> None:
    cara_directory = Path.home() / ".cara"
    settings = load_settings(cara_directory / "cara.yml")
    llm_settings = settings.llms
    switchable_model = SwitchableModel(
        llm_settings.models,
        llm_settings.default,
        service_tier=llm_settings.service_tier,
    )
    thread_store = ThreadStore(cara_directory / CONVERSATIONS_DATABASE)
    memory_notes = MemoryNotes(cara_directory)
    async with thread_store:
        dreamer = Dreamer(thread_store, switchable_model, memory_notes, cara_directory)
        until = datetime.now().astimezone()
        lookback = timedelta(hours=hours)
        changes = await dreamer.dream(until - lookback, until)
    if not changes:
        print("Nothing new to remember.")
    for change in changes:
        if change.entry is None:
            print(f"{change.file}: removed {change.replaced}")
        else:
            print(f"{change.file}: {change.entry}")


if __name__ == "__main__":
    _main()
