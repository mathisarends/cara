from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from cara.audio import AudioInput, Speaker, SwitchableOutput
from cara.extensions.local_audio import (
    LocalMicrophone,
    LocalOutputSettings,
    LocalSpeaker,
)
from cara.extensions.nodes import (
    NodeHub,
    NodeSpeakerSettings,
    RemoteMicrophone,
    RemoteSpeaker,
)
from cara.extensions.sonos import SonosSettings
from cara.extensions.wake_word import SwitchableWakeWord
from cara.extras import Extra, require_extra
from cara.settings import (
    AnyAudioOutputSettings,
    CaraSettings,
    MicrophoneSource,
    SettingsFile,
)
from cara.situation import RoomRouting
from cara.voice import CommandRule

from .video import VideoDevices, build_video


@dataclass(frozen=True, slots=True)
class DeviceRouting:
    node_hub: NodeHub
    video: VideoDevices
    output: SwitchableOutput
    wake_word: SwitchableWakeWord
    settings_file: SettingsFile
    rooms: RoomRouting | None
    command_rules: Callable[[], tuple[CommandRule, ...]]


def build_device_routing(root: Path, settings: CaraSettings) -> DeviceRouting:
    node_hub = NodeHub(settings.nodes)
    video = build_video(settings, node_hub)
    speakers = [
        _speaker(output_settings, node_hub)
        for output_settings in settings.audio.outputs
    ]
    switchable_output = SwitchableOutput(speakers, settings.audio.default)
    switchable_wake_word = SwitchableWakeWord(settings.wake_word)
    command_rules = settings.command_rules

    async def apply_settings(changed: CaraSettings) -> None:
        nonlocal command_rules
        await switchable_wake_word.apply(changed.wake_word)
        command_rules = changed.command_rules

    settings_file = SettingsFile(root / "cara.yml", listeners=[apply_settings])
    room_routing = _room_routing(settings, switchable_output)
    return DeviceRouting(
        node_hub,
        video,
        switchable_output,
        switchable_wake_word,
        settings_file,
        room_routing,
        command_rules=lambda: command_rules,
    )


def microphone_for(
    name: str, source: MicrophoneSource, node_hub: NodeHub
) -> AudioInput:
    if source == "node":
        node_link = node_hub.link(name)
        return RemoteMicrophone(node_link)
    return LocalMicrophone(source)


def _speaker(output_settings: AnyAudioOutputSettings, node_hub: NodeHub) -> Speaker:
    match output_settings:
        case LocalOutputSettings():
            return LocalSpeaker(output_settings)
        case SonosSettings():
            require_extra(Extra.SONOS, "Sonos outputs")
            from cara.extensions.sonos import SonosSpeaker

            return SonosSpeaker(output_settings)
        case NodeSpeakerSettings():
            node_link = node_hub.link(output_settings.name)
            return RemoteSpeaker(output_settings, node_link)


def _room_routing(
    settings: CaraSettings, switchable_output: SwitchableOutput
) -> RoomRouting | None:
    if not settings.rooms:
        return None
    return RoomRouting(
        settings.rooms,
        default_output=settings.audio.default,
        select_output=switchable_output.select,
        move_output=switchable_output.move,
    )
