from pathlib import Path

from harnessed import Host, Plugin

from cara.audio import BufferedAudio, Devices, OutputCommands
from cara.extensions.acknowledgements import SpokenAcknowledgements
from cara.extensions.barge_in import InterruptOnSpeech, InterruptOnWakeWord
from cara.extensions.chat import ChatOptions, ChatTerminal, TextChat
from cara.extensions.clock import ClockCommands
from cara.extensions.deepgram import Deepgram
from cara.extensions.earcons import Earcons
from cara.extensions.echo_cancellation import EchoCancellation, EchoCancellationSettings
from cara.extensions.listening_history import (
    ListeningHistory,
    ListeningSettings,
    ListeningStore,
)
from cara.extensions.memory import Dreamer, Dreaming
from cara.extensions.nodes import NodeServer
from cara.extensions.phrase_commands import PhraseCommands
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
from cara.speech import SpeechToText, TextToSpeech
from cara.voice import SpokenConversation, VoiceTurns

from .automations import build_automation_plugins
from .conversations import build_conversations, build_workspace
from .devices import DeviceRouting, build_device_routing, microphone_for
from .plugins import present_plugins


def create_host() -> Host:
    """Cara as she runs at home: listening, speaking and working in the background."""
    root = Path.home() / ".cara"
    settings = load_settings(root / "cara.yml")
    workspace = build_workspace(root, settings)
    devices = build_device_routing(root, settings)
    automations = build_automation_plugins(
        root, settings, devices.rooms, enable_heartbeat=True
    )
    conversations = build_conversations(settings, workspace, devices, automations.tools)
    listening_store = ListeningStore(root / "listening.sqlite3")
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

    # The host runs as long as Cara does: her conversations, devices, voice
    # and background jobs. Every session opens on it.
    plugins: list[Plugin | None] = [
        conversations,
        # Nodes join once the hub listens; their devices exist from the start.
        NodeServer(devices.node_hub) if settings.nodes.tokens else None,
        Devices(microphones, devices.output),
        EchoCancellation(echo_settings),
        BufferedAudio(),
        Earcons(sounds_dir=root / "sounds"),
        _hue_activity(root / "hue.yaml"),
        Deepgram(
            stt_model=settings.deepgram.stt_model,
            tts_model=settings.deepgram.tts_model,
            language_hints=settings.deepgram.stt_languages,
            eot_threshold=turn_taking.end_confidence,
            eager_eot_threshold=turn_taking.likely_end_threshold,
        ),
        SpeechToText(),
        TextToSpeech(voice_effect=settings.voice_effect),
        _acknowledgements(settings, workspace.model),
        *_direct_commands(root, settings, devices),
        _speaker_identification(root / "speakers"),
        _voice_recordings(settings),
        SpokenConversation(
            turn_taking.speech_start_timeout_seconds,
            early_response=turn_taking.early_response,
        ),
        WakeWordActivation(devices.wake_word),
        # Applies changes to cara.yml made outside Cara, such as in an editor.
        SettingsReload(devices.settings_file),
        _barge_in(settings.audio.barge_in),
        *automations.host_plugins,
        Dreaming(dreamer, settings.dreaming, root / "dreaming.json"),
        _camera_recording(settings),
        VoiceTurns(room_routing=devices.rooms),
        SkillReview(
            skill_reviewer,
            settings.skill_review,
            root / "skill-review" / "positions.json",
        ),
        ListeningHistory(listening_store, _listening_settings(settings)),
        # Voice turns and functions marked as traced outside the sessions.
        workspace.tracing.runtime_tracer() if workspace.tracing is not None else None,
    ]
    host_plugins = present_plugins(plugins)
    return Host(host_plugins)


def create_chat_host(options: ChatOptions) -> Host:
    """Cara with her tools and prompts, talking in the terminal instead of aloud.

    Reminders, routines and background tasks run as at home. The heartbeat,
    the nightly dream, the skill review and the Spotify archive do not.
    """
    root = options.home
    settings = load_settings(root / "cara.yml")
    llms = settings.llms
    if options.model is not None:
        llms = LlmSettings(default=options.model, models=llms.models)
    # Every chat turn is traced, in a Phoenix project apart from the voice
    # turns, as long as the "tracing" extra is installed.
    tracing = TracingSettings(
        endpoint=settings.tracing.endpoint,
        project=f"{settings.tracing.project}-chat",
        turn_log=installed(Extra.TRACING),
    )
    chat_settings = settings.model_copy(update={"llms": llms, "tracing": tracing})
    terminal = ChatTerminal(options.messages, interactive=options.interactive)
    workspace = build_workspace(root, chat_settings)
    devices = build_device_routing(root, chat_settings)
    automations = build_automation_plugins(
        root, chat_settings, devices.rooms, enable_heartbeat=False
    )
    conversations = build_conversations(
        chat_settings, workspace, devices, automations.tools
    )
    listening_store = ListeningStore(root / "listening.sqlite3")
    text_chat = TextChat(
        terminal, request_path=root / "last-request.md", wait=options.wait
    )
    # The archive copied into the chat, without fetching new plays from Spotify.
    listening_settings = ListeningSettings(spotify_poll_minutes=None)
    plugins: list[Plugin | None] = [
        conversations,
        _acknowledgements(chat_settings, workspace.model),
        # Due reminders and finished background tasks start turns in the chat.
        *automations.host_plugins,
        _camera_recording(chat_settings),
        ListeningHistory(listening_store, listening_settings),
        text_chat,
        workspace.tracing.runtime_tracer() if workspace.tracing is not None else None,
    ]
    host_plugins = present_plugins(plugins)
    return Host(host_plugins)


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
        model, language=language, priority=acknowledgements.priority
    )


def _direct_commands(
    root: Path, settings: CaraSettings, devices: DeviceRouting
) -> list[Plugin]:
    # The commands only run through a recognizer, so without one none is built.
    commands = settings.commands
    if commands is None:
        return []
    pack_extension = root / f"commands.{commands.language}.yml"
    plugins: list[Plugin | None] = [
        PhraseCommands(commands.language, pack_extension),
        OutputCommands(devices.output, room_routing=devices.rooms),
        ClockCommands(),
        _hue_commands(devices),
    ]
    return present_plugins(plugins)


def _speaker_identification(speakers: Path) -> SpeakerIdentification | None:
    # Recognizing who speaks needs speakers enrolled with the speakers CLI.
    if not (speakers / DATABASE_FILENAME).is_file():
        return None
    require_extra(Extra.SPEAKERS, "speaker identification")
    return SpeakerIdentification(speakers)


def _voice_recordings(settings: CaraSettings) -> VoiceRecordings | None:
    if settings.voice_recordings.endpoint is None:
        return None
    require_extra(Extra.RECORDINGS, "voice recordings")
    return VoiceRecordings(settings.voice_recordings)


def _hue_activity(rules_path: Path) -> Plugin | None:
    # Homes without Hue lights leave out the "hue" extra.
    if not installed(Extra.HUE):
        return None
    from cara.extensions.hue import HueActivity

    return HueActivity(rules_path)


def _hue_commands(devices: DeviceRouting) -> Plugin | None:
    # The lights of the room the user speaks from, named by its hue_room.
    if not installed(Extra.HUE):
        return None
    from cara.extensions.hue import HueCommands

    return HueCommands(devices.rooms)


def _camera_recording(settings: CaraSettings) -> Plugin | None:
    # Without the "camera" extra Cara has no eyes; build_conversations then
    # leaves out the camera tools as well.
    if not installed(Extra.CAMERA):
        return None
    from cara.extensions.camera import CameraRecording

    return CameraRecording(settings.camera)


def _listening_settings(settings: CaraSettings) -> ListeningSettings:
    # Without the "spotify" extra Cara keeps the archive but fetches no new plays.
    if installed(Extra.SPOTIFY):
        return settings.listening_history
    return ListeningSettings(spotify_poll_minutes=None)


def _barge_in(strategy: BargeInStrategy) -> Plugin:
    match strategy:
        case "speech":
            return InterruptOnSpeech()
        case "wake_word":
            return InterruptOnWakeWord()
