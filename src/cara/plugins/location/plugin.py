import httpx2
from harnessed import Plugin, PluginScope, tool

from cara.plugins.location.device import device_position
from cara.plugins.location.models import DevicePosition
from cara.plugins.location.photon import Photon


class Location(Plugin):
    async def setup(self, scope: PluginScope) -> None:
        http_client = httpx2.AsyncClient(timeout=3)
        await scope.enter(http_client)
        self._locality_lookup = Photon(http_client=http_client)

    @tool(readonly=True)
    async def device_location(self) -> DevicePosition:
        """Locate the device for nearby weather or shops. Use locality for web searches.

        For opening hours, check local_datetime and the specific branch's published
        hours for that date. Ask which branch if the location is ambiguous.
        """
        position = await device_position()
        position.locality = await self._locality_lookup(position)
        return position
