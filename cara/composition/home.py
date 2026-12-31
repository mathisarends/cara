from pathlib import Path

from harnessed import Plugin

from cara.audio import BufferedAudio, Devices
from cara.audio.echo_cancellation import EchoCancellation, EchoCancellationSettings
from cara.devices.nodes import NodeServer
from cara.extras import Extra, installed, require_extra
from cara.home.hue import HueBeatSync
from cara.home.presence import Presence, PresenceTracker, room_sensors
from cara.settings import (
    BargeInStrategy,
    CaraSettings,
    SettingsReload,
)
from cara.situation import Whereabouts
from cara.voice import VoiceTurns
from cara.voice.barge_in import InterruptOnSpeech, InterruptOnWakeWord
from cara.voice.earcons import Earcons
from cara.voice.openai_live import OpenAILive
from cara.voice.recording import ConversationRecording
from cara.voice.wake_word import WakeWordActivation
from cara.workspace.memory import SOUL

from .devices import DeviceRouting
from .plugins import ChannelPlugins
from .speakers import guest_access
from .workspace import ConversationWorkspace


def build_home_channel(
    settings: CaraSettings, workspace: ConversationWorkspace, devices: DeviceRouting
) -> ChannelPlugins:
    root = workspace.root
    presence = None
    presence_tracker = None
    whereabouts = None
    sensors = room_sensors(settings.rooms)
    if sensors:
        require_extra(Extra.PRESENCE, "presence sensors")
        whereabouts = Whereabouts()
        presence_tracker = PresenceTracker(workspace.situation, whereabouts)
        presence = Presence(settings.presence, sensors, presence_tracker)
    on_speech = presence_tracker.heard if presence_tracker is not None else None

    echo_settings = EchoCancellationSettings()
    maintenance = workspace.files.maintenance(
        workspace.model,
        workspace.conversation_store,
        dreaming=settings.dreaming,
        skill_review=settings.skill_review,
    )
    services = (
        NodeServer(devices.node_hub) if settings.nodes.tokens else None,
        Devices(devices.microphones, devices.output),
        EchoCancellation(echo_settings),
        BufferedAudio(),
        ConversationRecording(root / "recordings")
        if settings.audio.record_conversations
        else None,
        Earcons(sounds_dir=root / "sounds", timeout_sound=settings.audio.timeout_sound),
        presence,
        _hue_activity(
            root / "hue.yaml", settings, presence_tracker, beat_sync=devices.beat_sync
        ),
        OpenAILive(
            settings.openai_live,
            persona_key=SOUL,
            language=settings.language,
            voice_effect=settings.voice_effect,
            cameras=devices.video.cameras,
            on_speech=on_speech,
            guest_access=guest_access(workspace, settings),
        ),
        WakeWordActivation(devices.wake_word),
        SettingsReload(devices.settings_file),
        _barge_in(settings.audio.barge_in),
        *maintenance,
    )
    turns = VoiceTurns(
        room_routing=devices.rooms,
        whereabouts=whereabouts if settings.presence.follow else None,
    )
    return ChannelPlugins(services, turns)


def _hue_activity(
    rules_path: Path,
    settings: CaraSettings,
    presence_tracker: PresenceTracker | None,
    *,
    beat_sync: HueBeatSync | None,
) -> Plugin | None:
    if not installed(Extra.HUE):
        return None
    from cara.home.hue import HueActivity

    if presence_tracker is None:
        return HueActivity(rules_path, beat_sync=beat_sync)
    selectors = {
        room_id: room.hue_room
        for room_id, room in settings.rooms.items()
        if room.hue_room is not None
    }
    return HueActivity(
        rules_path,
        beat_sync=beat_sync,
        rooms=selectors,
        on_light_change=presence_tracker.light_changed,
    )


def _barge_in(strategy: BargeInStrategy) -> Plugin:
    match strategy:
        case "speech":
            return InterruptOnSpeech()
        case "wake_word":
            return InterruptOnWakeWord()
