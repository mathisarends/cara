from contextlib import AsyncExitStack

from sonosify import SonosClient

from cara.audio.outputs import AudioOutputFactory
from cara.audio.ports import AudioOutput
from cara.extensions.sonos.output import SonosOutput
from cara.extensions.sonos.settings import SonosSettings


class SonosOutputFactory(AudioOutputFactory):
    def __init__(self, settings: SonosSettings) -> None:
        self._settings = settings

    @property
    def settings(self) -> SonosSettings:
        return self._settings

    async def open(self, resources: AsyncExitStack) -> AudioOutput:
        sonos_client = SonosClient(self._settings.ip_address)
        await resources.enter_async_context(sonos_client)
        return SonosOutput(client=sonos_client, settings=self._settings)
