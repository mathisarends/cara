from datetime import datetime, timedelta

from .settings import ConversationSettings
from .store import ConversationStore, Exchange


class RecentDialogue:
    def __init__(
        self,
        conversation_store: ConversationStore | None,
        settings: ConversationSettings,
    ) -> None:
        self._conversation_store = conversation_store
        self._timeout = timedelta(minutes=settings.context_timeout_minutes)
        self._limit = settings.max_recent_exchanges
        self._exchanges: tuple[Exchange, ...] = ()
        self._revision = 0
        self._expires_at: datetime | None = None

    @property
    def was_reset(self) -> bool:
        store = self._conversation_store
        return store is not None and store.context_revision != self._revision

    async def reset(self) -> None:
        self._exchanges = ()
        self._expires_at = None
        if self._conversation_store is not None:
            await self._conversation_store.reset_context()

    def expired(self, now: datetime) -> bool:
        return self._expires_at is not None and now >= self._expires_at

    async def snapshot(self, now: datetime) -> tuple[Exchange, ...]:
        store = self._conversation_store
        if store is not None:
            self._revision = store.context_revision
            self._exchanges = await store.recent_dialogue(self._limit)
        self._exchanges = tuple(
            item for item in self._exchanges if now - item.ended_at < self._timeout
        )
        last = self._exchanges[-1].ended_at if self._exchanges else now
        self._expires_at = last + self._timeout
        return self._exchanges

    async def record(self, session_id: str, exchange: Exchange) -> None:
        if not exchange.user and not exchange.reply:
            return
        if self._conversation_store is not None:
            await self._conversation_store.record_exchange(
                session_id, exchange, context_revision=self._revision, limit=self._limit
            )
        if exchange.user and not self.was_reset:
            self._expires_at = exchange.ended_at + self._timeout
            self._exchanges = (*self._exchanges, exchange)[-self._limit :]
