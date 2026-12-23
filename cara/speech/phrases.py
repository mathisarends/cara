from collections.abc import AsyncGenerator, AsyncIterator


async def starting_with[T](first: T, rest: AsyncIterator[T]) -> AsyncGenerator[T]:
    yield first
    async for item in rest:
        yield item
