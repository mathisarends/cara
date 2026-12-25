from collections.abc import Awaitable, Callable, Mapping
from functools import partial

from harnessed import Plugin, hook

from cara.audio import SwitchableOutput
from cara.situation import RoomId, RoomSettings
from cara.voice import CollectCommands, VoiceCommand

from .settings import SonosRule, SonosSettings
from .speaker import SonosSpeaker


class SonosCommands(Plugin):
    def __init__(
        self,
        audio_output: SwitchableOutput,
        rooms: Mapping[RoomId, RoomSettings],
        *,
        on_music_stopped: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__()
        self._audio_output = audio_output
        self._rooms = rooms
        self._on_music_stopped = on_music_stopped
        self._sonos_outputs = {
            output.name
            for output in audio_output.options
            if isinstance(output, SonosSettings)
        }

    @hook(CollectCommands)
    def _contribute(self, event: CollectCommands) -> None:
        if event.room_id is None:
            self._controls(event, self._audio_output.selected.name, None, room_name="")
        for room_id, room in self._rooms.items():
            self._controls(event, room.music_output, room_id, room_name=room.name)

    def _controls(
        self,
        event: CollectCommands,
        name: str | None,
        room_id: str | None,
        *,
        room_name: str,
    ) -> None:
        if name is None or name not in self._sonos_outputs:
            return
        commands: dict[str, VoiceCommand] = {}
        for rule in event.rules:
            if not isinstance(rule, SonosRule):
                continue
            templates = rule.templates(event.room_id, room_id)
            if not templates:
                continue
            command = commands.get(rule.action)
            if command is None:
                summary, _ = _CONTROLS[rule.action]
                execute = partial(self._run, name, room_id, rule.action)
                command = VoiceCommand(f"{summary} on Sonos {name}", execute)
                commands[rule.action] = command
            phrases = (p.format(room=room_name) for p in templates)
            event.catalog.add(phrases, command)

    async def _run(self, name: str, room_id: str | None, action: str) -> None:
        speaker = await self._audio_output.connect(name)
        if not isinstance(speaker, SonosSpeaker):
            raise TypeError(f"Expected a Sonos output for {name}")
        _, operation = _CONTROLS[action]
        await operation(speaker)
        if action == "sonos.stop" and room_id is not None and self._on_music_stopped:
            await self._on_music_stopped(room_id)


_LOUDEST_WITHOUT_EXPLICIT_LEVEL = 60
_VOLUME_STEP = 10


async def _louder(speaker: SonosSpeaker) -> None:
    volume = await speaker.get_volume()
    if volume < _LOUDEST_WITHOUT_EXPLICIT_LEVEL:
        louder = min(volume + _VOLUME_STEP, _LOUDEST_WITHOUT_EXPLICIT_LEVEL)
        await speaker.set_volume(louder)


async def _quieter(speaker: SonosSpeaker) -> None:
    volume = await speaker.get_volume()
    await speaker.set_volume(max(volume - _VOLUME_STEP, 0))


_CONTROLS = {
    "sonos.pause": ("pause music", SonosSpeaker.pause_music),
    "sonos.resume": ("resume music", SonosSpeaker.play_music),
    "sonos.next": ("next track", SonosSpeaker.next_track),
    "sonos.stop": ("stop music", SonosSpeaker.stop_music),
    "sonos.louder": ("raise volume", _louder),
    "sonos.quieter": ("lower volume", _quieter),
}
