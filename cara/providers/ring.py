import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from time import monotonic

import httpx2
from pydantic import ValidationError

logger = logging.getLogger(__name__)
_BASE_COOLDOWN_SECONDS = 60
_MAX_COOLDOWN_SECONDS = 3600


class ProviderError(RuntimeError):
    """A provider is unavailable or returned an unusable response."""


@dataclass(slots=True)
class _Circuit:  # smelt: ignore[modeling/missing-dataclass-option] -- the ring updates circuit state in place.
    retry_at: float = 0
    failures: int = 0
    probing: bool = False


def _retry_after_seconds(response: httpx2.Response) -> float | None:
    value = response.headers.get("Retry-After", "").strip()
    return float(value) if value.isdecimal() else None


def _cooldown_seconds(failures: int, retry_after: float | None) -> float:
    if retry_after is None:
        retry_after = _BASE_COOLDOWN_SECONDS * 2.0 ** (failures - 1)
    return min(max(retry_after, 1), _MAX_COOLDOWN_SECONDS)


class ProviderRing[Name: StrEnum, Result, **Params]:
    """Calls providers in priority order and skips the ones whose circuit is open.

    A failing provider stays closed for a cooldown that doubles with each consecutive
    failure (or follows the provider's Retry-After), so quota-limited providers are
    probed rarely while the next provider in line serves the traffic.
    """

    def __init__(
        self,
        purpose: str,
        providers: tuple[tuple[Name, Callable[Params, Awaitable[Result]]], ...],
        *,
        timeout_seconds: float,
    ) -> None:
        self._purpose = purpose
        self._providers = providers
        self._timeout_seconds = timeout_seconds
        self._circuits = [_Circuit() for _ in self._providers]

    async def __call__(
        self, *args: Params.args, **kwargs: Params.kwargs
    ) -> tuple[Name, Result]:
        for index, (provider_name, provider) in enumerate(self._providers):
            circuit = self._circuits[index]
            if circuit.probing or monotonic() < circuit.retry_at:
                continue
            circuit.probing = circuit.retry_at > 0
            retry_after = None
            try:
                async with asyncio.timeout(self._timeout_seconds):
                    result = await provider(*args, **kwargs)
            except httpx2.HTTPStatusError as error:
                status = error.response.status_code
                if status in (400, 413, 422):
                    raise ValueError(
                        f"{provider_name} rejected the {self._purpose} request (HTTP {status})."
                    ) from error
                reason = f"HTTP {status}"
                retry_after = _retry_after_seconds(error.response)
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
                failures = circuit.failures + 1
                cooldown = _cooldown_seconds(failures, retry_after)
                self._circuits[index] = _Circuit(
                    retry_at=monotonic() + cooldown, failures=failures
                )
                logger.warning(
                    "%s provider %s unavailable (%s), retrying in %.0fs",
                    self._purpose,
                    provider_name,
                    reason,
                    cooldown,
                )
        raise ProviderError(
            f"All {self._purpose} providers are temporarily unavailable. Try again later."
        )
