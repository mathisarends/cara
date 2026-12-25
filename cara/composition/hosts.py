import copy
from pathlib import Path

from harnessed import Plugin

from cara.audio import BufferedAudio, Devices
from cara.extensions.acknowledgements import SpokenAcknowledgements
from cara.extensions.barge_in import InterruptOnSpeech, InterruptOnWakeWord
from cara.extensions.chat import ChatOptions, ChatTerminal, TextChat
from cara.extensions.deepgram import Deepgram
from cara.extensions.earcons import Earcons
from cara.extensions.echo_cancellation import EchoCancellation, EchoCancellationSettings
from cara.extensions.listening_history import (
    ListeningHistory,
    ListeningSettings,
)
from cara.extensions.memory import Dreamer, Dreaming
from cara.extensions.nodes import NodeServer
from cara.extensions.openai_transcription import OpenAITranscription
from cara.extensions.presence import Presence, PresenceTracker, room_sensors
from cara.extensions.skills import SkillReview, SkillReviewer
from cara.extensions.speakers import DATABASE_FILENAME, SpeakerIdentification
from cara.extensions.tracing import TracingSettings
from cara.extensions.voice_recordings import VoiceRecordings
from cara.extensions.wake_word import WakeWordActivation
from cara.extras import Extra, installed, require_extra
from cara.llms import LlmSettings, SwitchableModel
from cara.settings import (
    BargeInStrategy,
    CaraSettings,
    SettingsReload,
    load_settings,
)
from cara.situation import Whereabouts
from cara.speech import SpeechToText, TextToSpeech
from cara.voice import SpokenConversation, VoiceTurns

from .automations import build_automation_plugins
from .conversations import build_conversations, build_workspace
from .devices import build_device_routing, microphone_for
from .fast_path import command_plugins
from .plugins import present_plugins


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
    conversations = build_conversations(settings, workspace, devices, automations.tools)
    turn_taking = settings.turn_taking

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
        _hue_activity(root / "hue.yaml", settings, presence_tracker),
        _deepgram(settings),
        _speech_recognition(settings),
        *command_plugins(root, settings, devices.output),
        TextToSpeech(voice_effect=settings.voice_effect),
        _acknowledgements(settings, workspace.model),
        _speaker_identification(root / "speakers"),
        _voice_recordings(settings),
        SpokenConversation(
            turn_taking.speech_start_timeout_seconds,
            early_response=turn_taking.early_response,
            command_rules=devices.command_rules,
            on_speech=presence_tracker.heard if presence_tracker is not None else None,
        ),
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
        chat_settings, workspace, devices, automations.tools
    )
    text_chat = TextChat(
        terminal, request_path=root / "last-request.md", wait=options.wait
    )
    listening_settings = ListeningSettings(spotify_poll_minutes=None)
    plugins: list[Plugin | None] = [
        conversations,
        _acknowledgements(chat_settings, workspace.model),
        *automations.host_plugins,
        workspace.camera_recording,
        ListeningHistory(workspace.listening_store, listening_settings),
        text_chat,
        workspace.tracing.runtime_tracer() if workspace.tracing is not None else None,
    ]
    return present_plugins(plugins)


def _acknowledgements(
    settings: CaraSettings, switchable_model: SwitchableModel
) -> Plugin:
    language = settings.language
    acknowledgements = settings.acknowledgements
    if acknowledgements is None:
        return SpokenAcknowledgements(
            switchable_model, language=language, steering_only=True
        )
    model = switchable_model.model_for(acknowledgements.model)
    return SpokenAcknowledgements(
        model, language=language, service_tier=acknowledgements.service_tier
    )


def _deepgram(settings: CaraSettings) -> Deepgram:
    deepgram = settings.deepgram
    turn_taking = settings.turn_taking
    stt_model = deepgram.stt_model if settings.openai_transcription is None else None
    return Deepgram(
        stt_model=stt_model,
        tts_model=deepgram.tts_model,
        language_hints=deepgram.stt_languages,
        keyterms=deepgram.stt_keyterms,
        eot_threshold=turn_taking.end_confidence,
        eager_eot_threshold=turn_taking.likely_end_threshold,
    )


def _speech_recognition(settings: CaraSettings) -> Plugin:
    transcription = settings.openai_transcription
    if transcription is None:
        return SpeechToText()
    return OpenAITranscription(transcription, keyterms=settings.deepgram.stt_keyterms)


def _speaker_identification(speakers: Path) -> SpeakerIdentification | None:
    if not (speakers / DATABASE_FILENAME).is_file():
        return None
    require_extra(Extra.SPEAKERS, "speaker identification")
    return SpeakerIdentification(speakers)


def _voice_recordings(settings: CaraSettings) -> VoiceRecordings | None:
    if settings.voice_recordings.endpoint is None:
        return None
    require_extra(Extra.RECORDINGS, "voice recordings")
    return VoiceRecordings(settings.voice_recordings)


def _hue_activity(
    rules_path: Path, settings: CaraSettings, presence_tracker: PresenceTracker | None
) -> Plugin | None:
    if not installed(Extra.HUE):
        return None
    from cara.extensions.hue import HueActivity

    if presence_tracker is None:
        return HueActivity(rules_path)
    selectors = {
        room_id: room.hue_room
        for room_id, room in settings.rooms.items()
        if room.hue_room is not None
    }
    return HueActivity(
        rules_path, rooms=selectors, on_light_change=presence_tracker.light_changed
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
