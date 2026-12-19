from collections.abc import AsyncGenerator, AsyncIterator


async def starting_with(first: str, rest: AsyncIterator[str]) -> AsyncGenerator[str]:
    yield first
    async for phrase in rest:
        yield phrase
