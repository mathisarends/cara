import copy
from pathlib import Path

from harnessed import Plugin

from cara.audio import BufferedAudio, Devices
from cara.extensions.barge_in import InterruptOnSpeech, InterruptOnWakeWord
from cara.extensions.chat import ChatOptions, ChatTerminal, TextChat
from cara.extensions.earcons import Earcons
from cara.extensions.echo_cancellation import EchoCancellation, EchoCancellationSettings
from cara.extensions.hue import HueBeatSync
from cara.extensions.listening_history import (
    ListeningHistory,
    ListeningSettings,
)
from cara.extensions.memory import Dreamer, Dreaming
from cara.extensions.nodes import NodeServer
from cara.extensions.presence import Presence, PresenceTracker, room_sensors
from cara.extensions.skills import SkillReview, SkillReviewer
from cara.extensions.tracing import TracingSettings
from cara.extensions.wake_word import WakeWordActivation
from cara.extras import Extra, installed, require_extra
from cara.llms import LlmSettings
from cara.settings import (
    BargeInStrategy,
    CaraSettings,
    SettingsReload,
    load_settings,
)
from cara.situation import Whereabouts
from cara.voice import VoiceTurns

from .automations import build_automation_plugins
from .conversations import build_conversations, build_workspace
from .devices import build_device_routing, microphone_for
from .plugins import present_plugins
from .voice import acknowledgements, voice_plugins


def create_host() -> list[Plugin]:
    root = Path.home() / ".cara"
    settings = load_settings(root / "cara.yml")
    workspace = build_workspace(root, settings)
    presence = None
    presence_tracker = None
    whereabouts = None
    sensors = room_sensors(settings.rooms)
    if sensors:
        require_extra(Extra.PRESENCE, "presence sensors")
        whereabouts = Whereabouts()
        presence_tracker = PresenceTracker(workspace.situation, whereabouts)
        presence = Presence(settings.presence, sensors, presence_tracker)
    devices = build_device_routing(root, settings)
    automations = build_automation_plugins(
        root, settings, devices.rooms, enable_heartbeat=True
    )
    conversations = build_conversations(
        settings, workspace, devices, automation_tools=automations.tools
    )
    on_speech = presence_tracker.heard if presence_tracker is not None else None

    microphones = {
        name: microphone_for(name, source, devices.node_hub)
        for name, source in settings.audio.inputs.items()
    }
    echo_settings = EchoCancellationSettings()
    dreamer = Dreamer(workspace.threads, workspace.model, workspace.memory_notes, root)
    skill_reviewer = SkillReviewer(
        workspace.model, workspace.threads, workspace.skill_files
    )

    plugins: list[Plugin | None] = [
        conversations,
        NodeServer(devices.node_hub) if settings.nodes.tokens else None,
        Devices(microphones, devices.output),
        EchoCancellation(echo_settings),
        BufferedAudio(),
        Earcons(sounds_dir=root / "sounds"),
        presence,
        _hue_activity(
            root / "hue.yaml", settings, presence_tracker, beat_sync=workspace.beat_sync
        ),
        *voice_plugins(settings, workspace, devices, on_speech=on_speech),
        WakeWordActivation(devices.wake_word),
        SettingsReload(devices.settings_file),
        _barge_in(settings.audio.barge_in),
        *automations.host_plugins,
        Dreaming(dreamer, settings.dreaming, root / "dreaming.json"),
        workspace.camera_recording,
        VoiceTurns(
            room_routing=devices.rooms,
            whereabouts=whereabouts if settings.presence.follow else None,
        ),
        SkillReview(
            skill_reviewer,
            settings.skill_review,
            root / "skill-review" / "positions.json",
        ),
        ListeningHistory(workspace.listening_store, _listening_settings(settings)),
        workspace.tracing.runtime_tracer() if workspace.tracing is not None else None,
    ]
    return present_plugins(plugins)


def create_chat_host(options: ChatOptions) -> list[Plugin]:
    root = options.home
    settings = load_settings(root / "cara.yml")
    llms = settings.llms
    if options.model is not None:
        llms = LlmSettings(default=options.model, models=llms.models)
    tracing = TracingSettings(
        endpoint=settings.tracing.endpoint,
        project=f"{settings.tracing.project}-chat",
        turn_log=installed(Extra.TRACING),
    )
    chat_settings = copy.replace(settings, llms=llms, tracing=tracing)
    terminal = ChatTerminal(options.messages, interactive=options.interactive)
    workspace = build_workspace(root, chat_settings)
    devices = build_device_routing(root, chat_settings)
    automations = build_automation_plugins(
        root, chat_settings, devices.rooms, enable_heartbeat=False
    )
    conversations = build_conversations(
        chat_settings, workspace, devices, automation_tools=automations.tools
    )
    text_chat = TextChat(
        terminal, request_path=root / "last-request.md", wait=options.wait
    )
    listening_settings = ListeningSettings(spotify_poll_minutes=None)
    plugins: list[Plugin | None] = [
        conversations,
        acknowledgements(chat_settings, workspace.model),
        *automations.host_plugins,
        workspace.camera_recording,
        ListeningHistory(workspace.listening_store, listening_settings),
        text_chat,
        workspace.tracing.runtime_tracer() if workspace.tracing is not None else None,
    ]
    return present_plugins(plugins)


def _hue_activity(
    rules_path: Path,
    settings: CaraSettings,
    presence_tracker: PresenceTracker | None,
    *,
    beat_sync: HueBeatSync | None,
) -> Plugin | None:
    if not installed(Extra.HUE):
        return None
    from cara.extensions.hue import HueActivity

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


def _listening_settings(settings: CaraSettings) -> ListeningSettings:
    if installed(Extra.SPOTIFY):
        return settings.listening_history
    return ListeningSettings(spotify_poll_minutes=None)


def _barge_in(strategy: BargeInStrategy) -> Plugin:
    match strategy:
        case "speech":
            return InterruptOnSpeech()
        case "wake_word":
            return InterruptOnWakeWord()
