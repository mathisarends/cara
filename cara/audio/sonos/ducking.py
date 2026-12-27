import asyncio
import logging
from dataclasses import dataclass

from sonosify import SpeakerClient, TransportState

from cara.audio import Ducking

logger = logging.getLogger(__name__)

_DUCK_EXPIRY_SECONDS = 12
_COMMAND_TIMEOUT_SECONDS = 0.5


class SonosDucking:
    def __init__(
        self, sonos_client: SpeakerClient, thinking_volume_percent: int
    ) -> None:
        self._sonos_client = sonos_client
        self._thinking_volume_percent = thinking_volume_percent
        self._volume: _TemporaryVolume | None = None
        self._renewal: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    async def music_playing(self) -> bool:
        try:
            async with asyncio.timeout(_COMMAND_TIMEOUT_SECONDS):
                transport = await self._sonos_client.get_transport_info()
                return transport.state is TransportState.PLAYING
        except Exception:
            logger.warning("Could not check Sonos playback", exc_info=True)
            return False

    async def set_level(self, level: Ducking) -> None:
        async with self._lock:
            if level is Ducking.SPEECH:
                if self._renewal is None:
                    self._renewal = asyncio.create_task(self._renew())
                    await self._duck()
                await self._restore_volume()
                return
            if level is Ducking.THINKING:
                await self._lower_volume()
            else:
                await self._restore_volume()
            await self._unduck()

    async def get_volume(self) -> int:
        async with self._lock:
            observed = await self._sonos_client.get_volume()
            temporary = self._volume
            if temporary is not None and observed == temporary.reduced:
                return temporary.original
            self._volume = None
            return observed

    async def set_volume(self, volume: int) -> None:
        async with self._lock:
            await self._sonos_client.set_volume(volume)
            self._volume = None

    async def _renew(self) -> None:
        while True:
            await asyncio.sleep(_DUCK_EXPIRY_SECONDS / 2)
            await self._duck()

    async def _duck(self) -> None:
        try:
            async with asyncio.timeout(_COMMAND_TIMEOUT_SECONDS):
                await self._sonos_client.duck(
                    duration_millis=_DUCK_EXPIRY_SECONDS * 1000
                )
        except Exception:
            logger.warning("Could not duck Sonos playback", exc_info=True)

    async def _unduck(self) -> None:
        renewal = self._renewal
        if renewal is None:
            return
        renewal.cancel()
        await asyncio.gather(renewal, return_exceptions=True)
        try:
            async with asyncio.timeout(_COMMAND_TIMEOUT_SECONDS):
                await self._sonos_client.unduck()
        except Exception:
            logger.warning("Could not release Sonos ducking", exc_info=True)
        self._renewal = None

    async def _lower_volume(self) -> None:
        if self._volume is not None or self._thinking_volume_percent == 100:
            return
        if not await self.music_playing():
            return
        try:
            async with asyncio.timeout(_COMMAND_TIMEOUT_SECONDS):
                original = await self._sonos_client.get_volume()
                reduced = max(1, round(original * self._thinking_volume_percent / 100))
                if reduced < original:
                    self._volume = _TemporaryVolume(original, reduced)
                    await self._sonos_client.set_volume(reduced)
        except Exception:
            logger.warning("Could not set Sonos thinking volume", exc_info=True)

    async def _restore_volume(self) -> None:
        temporary = self._volume
        if temporary is None:
            return
        try:
            async with asyncio.timeout(_COMMAND_TIMEOUT_SECONDS):
                observed = await self._sonos_client.get_volume()
                if observed == temporary.reduced:
                    await self._sonos_client.set_volume(temporary.original)
                self._volume = None
        except Exception:
            logger.warning("Could not restore Sonos volume", exc_info=True)


@dataclass(frozen=True, slots=True)
class _TemporaryVolume:
    original: int
    reduced: int
