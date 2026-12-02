import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from time import monotonic

import httpx2
from pydantic import ValidationError

logger = logging.getLogger(__name__)
_COOLDOWN_SECONDS = 60
_TIMEOUT_SECONDS = 8


class ProviderError(RuntimeError):
    """A provider is unavailable or returned an unusable response."""


@dataclass(slots=True)
class _Circuit:  # smelt: ignore[modeling/missing-dataclass-option] -- the ring updates circuit state in place.
    retry_at: float = 0
    probing: bool = False


class ProviderRing[Name: StrEnum, Result, **Params]:
    def __init__(
        self,
        purpose: str,
        providers: tuple[tuple[Name, Callable[Params, Awaitable[Result]]], ...],
        *,
        rotate: bool,
    ) -> None:
        self._purpose = purpose
        self._providers = providers
        self._rotate = rotate
        self._circuits = [_Circuit() for _ in self._providers]
        self._cursor = 0

    async def __call__(
        self, *args: Params.args, **kwargs: Params.kwargs
    ) -> tuple[Name, Result]:
        start = self._cursor
        count = len(self._providers)
        if self._rotate:
            self._cursor = (start + 1) % count
        for offset in range(count):
            index = (start + offset) % count
            circuit = self._circuits[index]
            if circuit.probing or monotonic() < circuit.retry_at:
                continue
            provider_name, provider = self._providers[index]
            circuit.probing = circuit.retry_at > 0
            try:
                async with asyncio.timeout(_TIMEOUT_SECONDS):
                    result = await provider(*args, **kwargs)
            except httpx2.HTTPStatusError as error:
                status = error.response.status_code
                if status in (400, 413, 422):
                    raise ValueError(
                        f"{provider_name} rejected the {self._purpose} request (HTTP {status})."
                    ) from error
                reason = f"HTTP {status}"
            except (
                httpx2.RequestError,
                TimeoutError,
                ProviderError,
                ValidationError,
            ) as error:
                reason = type(error).__name__
            else:
                if circuit.probing:
                    self._circuits[index] = _Circuit()
                return provider_name, result
            finally:
                circuit.probing = False
            # Replace the state so older in-flight requests cannot reopen a recovered circuit.
            if self._circuits[index] is circuit:
                self._circuits[index] = _Circuit(
                    retry_at=monotonic() + _COOLDOWN_SECONDS
                )
                logger.warning(
                    "%s provider %s unavailable (%s)",
                    self._purpose,
                    provider_name,
                    reason,
                )
        raise ProviderError(
            f"All {self._purpose} providers are temporarily unavailable. Try again later."
        )
