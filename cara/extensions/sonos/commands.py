from collections.abc import Awaitable, Callable, Mapping
from functools import partial

from harnessed import Plugin, hook

from cara.audio import SwitchableOutput
from cara.situation import RoomSettings
from cara.voice import CollectCommands, VoiceCommand

from .settings import SonosSettings
from .speaker import SonosSpeaker

type _Operation = Callable[[SonosSpeaker], Awaitable[None]]


class SonosCommands(Plugin):
    """Control the music output even when speech uses a different speaker."""

    def __init__(
        self, audio_output: SwitchableOutput, rooms: Mapping[str, RoomSettings]
    ) -> None:
        super().__init__()
        self._audio_output = audio_output
        self._rooms = rooms
        self._sonos_outputs = {
            output.name
            for output in audio_output.options
            if isinstance(output, SonosSettings)
        }

    @hook(CollectCommands)
    def _contribute(self, event: CollectCommands) -> None:
        if event.room_id is None:
            name = self._audio_output.selected.name
        else:
            room = self._rooms[event.room_id]
            name = room.music_output
        if name is None or name not in self._sonos_outputs:
            return
        for summary, phrases, operation in _CONTROLS:
            execute = partial(self._run, name, operation)
            command = VoiceCommand(f"{summary} on Sonos {name}", execute)
            event.catalog.add(phrases, command)

    async def _run(self, name: str, operation: _Operation) -> None:
        speaker = await self._audio_output.connect(name)
        if not isinstance(speaker, SonosSpeaker):
            raise TypeError(f"Expected a Sonos output for {name}")
        await operation(speaker)


async def _louder(speaker: SonosSpeaker) -> None:
    volume = await speaker.get_volume()
    # Match the Sonos skill's cap for requests without an explicit level.
    if volume < 60:
        await speaker.set_volume(min(volume + 10, 60))


async def _quieter(speaker: SonosSpeaker) -> None:
    volume = await speaker.get_volume()
    await speaker.set_volume(max(volume - 10, 0))


_CONTROLS = (
    (
        "pause music",
        ("Pause", "Musik pausieren", "Spotify pausieren", "Pausiere Spotify"),
        SonosSpeaker.pause_music,
    ),
    (
        "resume music",
        ("Weiter", "Musik weiter", "Spiel weiter", "Spotify weiter", "Spotify an"),
        SonosSpeaker.play_music,
    ),
    (
        "next track",
        ("Nächster Song", "Nächster Titel", "Nächstes Lied"),
        SonosSpeaker.next_track,
    ),
    (
        "stop music",
        ("Stopp", "Musik aus", "Spotify aus"),
        SonosSpeaker.stop_music,
    ),
    ("raise volume", ("Lauter", "Lauter?", "Musik lauter"), _louder),
    ("lower volume", ("Leiser", "Leiser?", "Leise", "Musik leiser"), _quieter),
)
