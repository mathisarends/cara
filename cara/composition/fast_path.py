from collections.abc import Iterator
from pathlib import Path

from harnessed import Plugin

from cara.audio import SwitchableOutput
from cara.extensions.hue import HueBeatSync
from cara.extensions.sonos import SonosSettings
from cara.extras import Extra, installed, require_extra
from cara.settings import CaraSettings


def command_plugins(
    root: Path,
    settings: CaraSettings,
    audio_output: SwitchableOutput,
    *,
    beat_sync: HueBeatSync | None,
) -> Iterator[Plugin]:
    fast_path = settings.fast_path
    if fast_path is None:
        return
    if installed(Extra.HUE) and any(room.hue_room for room in settings.rooms.values()):
        from cara.extensions.hue import HueCommands

        yield HueCommands(settings.rooms)
    if any(isinstance(output, SonosSettings) for output in audio_output.options):
        require_extra(Extra.SONOS, "Sonos voice commands")
        from cara.extensions.sonos import SonosCommands

        async def music_stopped(room_id: str) -> None:
            area = settings.rooms[room_id].hue_area
            if beat_sync is not None and area is not None:
                await beat_sync.stop_with_music(area)

        yield SonosCommands(
            audio_output, settings.rooms, on_music_stopped=music_stopped
        )
    if fast_path.vosk_model is not None:
        require_extra(Extra.LOCAL_COMMANDS, "Local voice recognition")
        from cara.extensions.local_commands import LocalCommands

        model_path = root / fast_path.vosk_model.expanduser()
        yield LocalCommands(model_path)
