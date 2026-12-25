import asyncio
import sys
from concurrent.futures import Future
from functools import partial

from harnessed import Plugin, PluginScope

from .settings import PresenceSettings, Sensor
from .tracker import PresenceTracker

_EXPIRY_INTERVAL_SECONDS = 1


class Presence(Plugin):
    def __init__(
        self,
        settings: PresenceSettings,
        sensors: tuple[Sensor, ...],
        presence_tracker: PresenceTracker,
    ) -> None:
        super().__init__()
        self._presence_tracker = presence_tracker
        self._settings = settings
        self._sensors = sensors

    async def setup(self, scope: PluginScope) -> None:
        loop = asyncio.get_running_loop()
        expiry = asyncio.create_task(self._expire(), name="presence-expiry")
        stop = Future[None]()
        if sys.platform == "win32" and not isinstance(loop, asyncio.SelectorEventLoop):
            watcher = loop.run_in_executor(None, self._run_selector, loop, stop)
        else:
            watcher = asyncio.create_task(self._watch(loop, stop), name="presence-mqtt")

        async def close() -> None:
            stop.set_result(None)
            expiry.cancel()
            await asyncio.gather(expiry, return_exceptions=True)
            await watcher

        scope.effect(close)

    def _run_selector(
        self, host: asyncio.AbstractEventLoop, stop: Future[None]
    ) -> None:
        asyncio.run(self._watch(host, stop), loop_factory=asyncio.SelectorEventLoop)

    async def _watch(self, host: asyncio.AbstractEventLoop, stop: Future[None]) -> None:
        from .zigbee import (  # noqa: PLC0415 -- needs the presence extra
            ZigbeeSensors,
            connect_sensors,
        )

        def sensor_changed(sensor: Sensor, *, active: bool | None) -> None:
            update = partial(
                self._presence_tracker.sensor_changed, sensor, active=active
            )
            host.call_soon_threadsafe(update)

        zigbee = connect_sensors(self._settings)
        sensors = ZigbeeSensors(
            zigbee,
            self._sensors,
            changed=sensor_changed,
            disconnected=partial(
                host.call_soon_threadsafe, self._presence_tracker.disconnected
            ),
        )
        zigbee.on(None, sensors.handle)
        try:
            async with asyncio.TaskGroup() as tasks:
                connecting = tasks.create_task(zigbee.connect())
                await asyncio.wrap_future(stop)
                connecting.cancel()
        finally:
            await zigbee.close()

    async def _expire(self) -> None:
        while True:
            await asyncio.sleep(_EXPIRY_INTERVAL_SECONDS)
            self._presence_tracker.expire()
