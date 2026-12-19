import asyncio
import re
from collections.abc import AsyncGenerator, AsyncIterator


async def speakable_phrases(deltas: AsyncIterator[str]) -> AsyncGenerator[str]:
    """Flush complete words on a pause without cancelling the model stream."""
    buffer = ""
    first_phrase = True
    deadline: float | None = None
    loop = asyncio.get_running_loop()
    pending = asyncio.ensure_future(anext(deltas, None))
    try:
        while True:
            timeout = None if deadline is None else max(0, deadline - loop.time())
            done, _ = await asyncio.wait((pending,), timeout=timeout)
            if not done:
                boundary = max(buffer.rfind(" "), buffer.rfind("\n")) + 1
                if buffer[:boundary].strip():
                    yield buffer[:boundary]
                    buffer = buffer[boundary:]
                    first_phrase = False
                deadline = None
                continue
            chunk = pending.result()
            if chunk is None:
                if buffer.strip():
                    yield buffer
                return
            buffer += chunk
            while boundary := _phrase_boundary(buffer, first_phrase):
                phrase, buffer = buffer[:boundary], buffer[boundary:]
                if phrase.strip():
                    yield phrase
                    first_phrase = False
                deadline = None
            if buffer.strip() and deadline is None:
                deadline = loop.time() + (0.25 if first_phrase else 2.0)
            pending = asyncio.ensure_future(anext(deltas, None))
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


_PUNCTUATION = re.compile(r"[.!?;:,\n](?:\s|$)")
_EARLY_FIRST_PHRASE_LENGTH = (0, 56)
_PROSODIC_PHRASE_LENGTH = (80, 220)


def _phrase_boundary(text: str, first_phrase: bool) -> int:
    # After the first audio, larger phrases preserve prosody and conserve
    # the speech provider's flush budget.
    minimum, maximum = (
        _EARLY_FIRST_PHRASE_LENGTH if first_phrase else _PROSODIC_PHRASE_LENGTH
    )
    punctuation = _PUNCTUATION.search(text, minimum, maximum)
    if punctuation:
        return punctuation.end()
    if len(text) < maximum:
        return 0
    return text.rfind(" ", 0, maximum) + 1 or maximum
