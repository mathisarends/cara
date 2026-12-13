from collections.abc import AsyncGenerator, AsyncIterator


async def starting_with(first: str, rest: AsyncIterator[str]) -> AsyncGenerator[str]:
    """``first`` followed by the phrases of ``rest``, such as one already read ahead."""
    yield first
    async for phrase in rest:
        yield phrase
