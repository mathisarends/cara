from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from harnessed import Plugin

from cara.audio import AudioInput, OutputSwitching, Speaker, SwitchableOutput
from cara.audio.local import (
    LocalMicrophone,
    LocalOutputSettings,
    LocalSpeaker,
)
from cara.audio.sonos import SonosSettings
from cara.devices.nodes import (
    NodeHub,
    NodeSpeakerSettings,
    RemoteMicrophone,
    RemoteSpeaker,
)
from cara.extras import Extra, require_extra
from cara.home.hue import BeatSyncTools, HueBeatSync
from cara.settings import (
    AnyAudioOutputSettings,
    CaraSettings,
    MicrophoneSource,
    SettingsFile,
)
from cara.situation import RoomRouting
from cara.voice.wake_word import SwitchableWakeWord, WakeWordSwitching

from .video import VideoDevices, build_video


@dataclass(frozen=True, slots=True)
class DeviceRouting:
    node_hub: NodeHub
    video: VideoDevices
    microphones: Mapping[str, AudioInput]
    output: SwitchableOutput
    wake_word: SwitchableWakeWord
    settings_file: SettingsFile
    rooms: RoomRouting | None
    beat_sync: HueBeatSync | None


def build_device_routing(root: Path, settings: CaraSettings) -> DeviceRouting:
    node_hub = NodeHub(settings.nodes)
    video = build_video(settings, node_hub)
    microphones = {
        name: _microphone(name, source, node_hub)
        for name, source in settings.audio.inputs.items()
    }
    speakers = [
        _speaker(output_settings, node_hub)
        for output_settings in settings.audio.outputs
    ]
    switchable_output = SwitchableOutput(speakers, settings.audio.default)
    switchable_wake_word = SwitchableWakeWord(settings.wake_word)
    settings_file = SettingsFile(
        root / "cara.yml",
        listeners=[lambda changed: switchable_wake_word.apply(changed.wake_word)],
    )
    room_routing = _room_routing(settings, switchable_output)
    beat_sync = None
    if settings.hue_beatsync is not None:
        beat_sync = HueBeatSync(settings.hue_beatsync)
    return DeviceRouting(
        node_hub,
        video,
        microphones,
        switchable_output,
        switchable_wake_word,
        settings_file,
        room_routing,
        beat_sync,
    )


def device_tools(devices: DeviceRouting) -> tuple[Plugin | None, ...]:
    return (
        WakeWordSwitching(devices.wake_word, devices.settings_file),
        OutputSwitching(
            devices.output,
            devices.microphones,
            room_routing_enabled=devices.rooms is not None,
        ),
        devices.video.tools,
        BeatSyncTools(devices.beat_sync) if devices.beat_sync is not None else None,
    )


def _microphone(name: str, source: MicrophoneSource, node_hub: NodeHub) -> AudioInput:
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
            from cara.audio.sonos import SonosSpeaker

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
