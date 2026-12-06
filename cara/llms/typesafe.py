from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager

from httpx2 import AsyncBaseTransport
from typesafe_sdk import AsyncTypeSafeClient, Content, Question, SystemOneResponse

from .settings import SystemOneSettings


class SystemOneModel:
    """Evaluate named decision questions against shared input in one request."""

    def __init__(self, typesafe_client: AsyncTypeSafeClient) -> None:
        self._typesafe_client = typesafe_client

    async def decide(
        self, state: Content, questions: Mapping[str, Question]
    ) -> SystemOneResponse:
        """Return typed answers, confidence, and usage from the model."""
        return await self._typesafe_client.system_one(state=state, questions=questions)


@asynccontextmanager
async def open_system_one(
    settings: SystemOneSettings, *, transport: AsyncBaseTransport | None = None
) -> AsyncGenerator[SystemOneModel]:
    """Open a reusable System One connection using ``TYPESAFE_API_KEY``."""
    base_url = str(settings.base_url) if settings.base_url is not None else None
    typesafe_client = AsyncTypeSafeClient(
        model=settings.model,
        base_url=base_url,
        transport=transport,
        # Compatible servers can accept JSON without implementing zstd.
        compression=False,
    )
    async with typesafe_client:
        model = SystemOneModel(typesafe_client)
        yield model
