import asyncio
import logging
from pathlib import Path

from harnessed import Agent, Host, Plugin
from harnessed.context import Compaction, Context
from harnessed.plugins import Filesystem, LocalWorkspace, Shell

from .agent import Conversations, run_channels
from .audio import (
    AudioOutputFactory,
    BufferedAudio,
    Devices,
    OutputSwitching,
    SwitchableOutput,
    SwitchableOutputDevices,
)
from .extensions.acknowledgements import SpokenAcknowledgements
from .extensions.automations import (
    AlarmTools,
    Automations,
    AutomationStore,
    AutomationTools,
    Heartbeat,
    HeartbeatTools,
    Scheduler,
    TaskQuestions,
)
from .extensions.barge_in import InterruptOnSpeech, InterruptOnWakeWord
from .extensions.bundles import BundleLibrary, Bundles
from .extensions.camera import Camera, CameraRecording, Recorder, Webcam
from .extensions.clock import Clock
from .extensions.deepgram import Deepgram
from .extensions.earcons import Earcons
from .extensions.echo_cancellation import EchoCancellation, EchoCancellationSettings
from .extensions.guardrails import ReadBeforeOverwrite
from .extensions.hue import HueActivity
from .extensions.language import Language
from .extensions.listening_history import (
    ListeningHistory,
    ListeningStore,
    ListeningTools,
)
from .extensions.local_audio import (
    LocalMicrophone,
    LocalOutputFactory,
    LocalOutputSettings,
)
from .extensions.memory import Dreamer, Dreaming, Memory, MemoryNotes, MemoryTool
from .extensions.progress_updates import ProgressUpdates
from .extensions.skills import SkillFiles, SkillReview, SkillReviewer, WorkspaceSkills
from .extensions.sonos import SonosOutputFactory, SonosSettings
from .extensions.speakers import DATABASE_FILENAME, SpeakerIdentification
from .extensions.thread_history import ThreadHistory
from .extensions.tracing import Tracing
from .extensions.voice_recordings import VoiceRecordings
from .extensions.wake_word import WakeWordActivation
from .extensions.weather import Weather
from .extensions.web_search import WebSearch
from .llms import ModelSwitching, SwitchableModel
from .settings import (
    AnyAudioOutputSettings,
    BargeInStrategy,
    CaraSettings,
    load_settings,
)
from .situation import RoomRouting, Situation, SituationalAwareness
from .speech import SpeechToText, TextToSpeech
from .threads import ThreadStore
from .voice import RoomAnnouncements, SpokenConversation, VoiceTurns


def run_agent() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        host = create_host()
        asyncio.run(run_channels(host))
    except KeyboardInterrupt:
        pass


def create_host() -> Host:
    root = Path.home() / ".cara"
    settings = load_settings(root / "cara.yml")
    turn_taking = settings.turn_taking

    # Collaborators that several plugins share.
    thread_store = ThreadStore(root / "threads.sqlite3")
    switchable_model = SwitchableModel(settings.llms.models, settings.llms.default)
    output_factories = [
        _audio_output_factory(output_settings)
        for output_settings in settings.audio.outputs
    ]
    switchable_output = SwitchableOutput(output_factories, settings.audio.default)
    room_routing = _room_routing(settings, switchable_output)
    automation_store = AutomationStore(root / "automations.sqlite3")
    scheduler = Scheduler(automation_store, settings.automations)
    heartbeat = _heartbeat(settings, automation_store, root)
    listening_store = ListeningStore(root / "listening.sqlite3")
    webcam = Webcam(settings.camera)
    # A recording outlives the session that started it, so Cara can watch
    # beyond the end of a voice conversation.
    recorder = Recorder(webcam, settings.camera.max_recording_seconds)
    # Runtime plugins report into the situation; every conversation is shown it.
    situation = Situation()
    microphone_factories = {
        name: LocalMicrophone(index) for name, index in settings.audio.inputs.items()
    }
    device_factory = SwitchableOutputDevices(microphone_factories, switchable_output)
    echo_settings = EchoCancellationSettings()
    # Cara and her nightly dream change the memory files through the same notes,
    # so neither overwrites the other's changes.
    memory_notes = MemoryNotes(root)
    dreamer = Dreamer(thread_store, switchable_model, memory_notes, root)
    # Skills are workspace folders that Cara maintains through skill_manage and
    # the background review. Harnessed rejects a missing skill folder, so an
    # empty workspace starts with an empty one.
    skills = root / "skills"
    skills.mkdir(parents=True, exist_ok=True)
    skill_files = SkillFiles(skills, root / "skill-review" / "versions")
    skill_reviewer = SkillReviewer(switchable_model, thread_store, skill_files)
    # Bundles package skills, MCP servers and plugins that Cara can enable
    # while she runs; the enabled ones return in every conversation.
    bundles = root / "bundles"
    bundles.mkdir(exist_ok=True)
    bundle_library = BundleLibrary(bundles, root / "bundles.yaml")
    tracing = None
    if settings.tracing.enabled:
        tracing = Tracing(settings.tracing, root / "traces")

    instructions = None
    if room_routing is not None:
        instructions = room_routing.instructions(settings.audio.music_devices)
    # The model Cara currently runs on sets when to compact.
    compaction = Compaction(trigger=switchable_model.reaches_compaction)
    context = Context(compaction=compaction)

    # What Cara can do in any session: in the conversation and in a task alike.
    workspace = _present(
        Language(settings.language),
        WebSearch(),
        Weather(),
        Clock(),
        SituationalAwareness(situation),
        LocalWorkspace(root=root),
        Filesystem(),
        ReadBeforeOverwrite(),
        # Runs any program, as Hermes Agent's terminal does.
        Shell(),
        WorkspaceSkills(skill_files, root),
        Bundles(bundle_library),
        ListeningTools(listening_store),
        MemoryTool(memory_notes),
        # Background tasks are traced too, as sessions of their own.
        tracing.agent_tracer() if tracing is not None else None,
    )
    # The memory files change, so they come last and keep the prompt before
    # them cacheable.
    memory = Memory(root)
    conversation_plugins = _present(
        *workspace,
        ModelSwitching(switchable_model),
        OutputSwitching(
            switchable_output, room_routing_enabled=room_routing is not None
        ),
        ProgressUpdates(),
        Camera(webcam, recorder),
        ThreadHistory(thread_store),
        AutomationTools(scheduler, room_routing),
        AlarmTools(scheduler, room_routing),
        HeartbeatTools(heartbeat) if heartbeat is not None else None,
        RoomAnnouncements(room_routing) if room_routing is not None else None,
        memory,
    )
    conversation = Agent(
        model=switchable_model,
        instructions=instructions,
        context=context,
        plugins=conversation_plugins,
    )
    # A task works in the workspace but never acts for the conversation it
    # left, and it reaches the user only with a question.
    task_plugins = [*workspace, TaskQuestions(scheduler), memory]
    task = Agent(model=switchable_model, context=context, plugins=task_plugins)
    conversations = Conversations(
        conversation,
        task,
        thread_store=thread_store,
        thread_settings=settings.threads,
    )

    # The host runs as long as Cara does: her conversations, devices, voice
    # and background jobs. Every session above opens on it.
    host_plugins = _present(
        conversations,
        Devices(device_factory),
        EchoCancellation(echo_settings),
        BufferedAudio(),
        Earcons(),
        HueActivity(root / "hue.yaml"),
        Deepgram(
            stt_model=settings.deepgram.stt_model,
            tts_model=settings.deepgram.tts_model,
            eot_threshold=turn_taking.end_confidence,
            eager_eot_threshold=turn_taking.likely_end_threshold,
        ),
        SpeechToText(),
        TextToSpeech(),
        _acknowledgements(settings, switchable_model),
        _speaker_identification(root / "speakers"),
        _voice_recordings(settings),
        SpokenConversation(
            turn_taking.speech_start_timeout_seconds,
            early_response=turn_taking.early_response,
        ),
        WakeWordActivation(settings.wake_word),
        _barge_in(settings.audio.barge_in),
        Automations(scheduler, heartbeat),
        Dreaming(dreamer, settings.dreaming, root / "dreaming.json"),
        CameraRecording(recorder),
        VoiceTurns(room_routing=room_routing),
        SkillReview(
            skill_reviewer,
            thread_store,
            settings.skill_review,
            root / "skill-review" / "positions.json",
        ),
        ListeningHistory(listening_store, settings.listening_history),
        # Voice turns and functions marked as traced outside the sessions.
        tracing.runtime_tracer() if tracing is not None else None,
    )
    return Host(host_plugins)


def _present(*plugins: Plugin | None) -> list[Plugin]:
    # Optional plugins are None when cara.yml or the workspace leaves them out.
    return [plugin for plugin in plugins if plugin is not None]


def _audio_output_factory(
    output_settings: AnyAudioOutputSettings,
) -> AudioOutputFactory:
    match output_settings:
        case LocalOutputSettings():
            return LocalOutputFactory(output_settings)
        case SonosSettings():
            return SonosOutputFactory(output_settings)


def _room_routing(
    settings: CaraSettings, switchable_output: SwitchableOutput
) -> RoomRouting | None:
    if not settings.rooms:
        return None
    return RoomRouting(
        settings.rooms,
        default_output=settings.audio.default,
        select_output=switchable_output.select,
    )


def _heartbeat(
    settings: CaraSettings, automation_store: AutomationStore, root: Path
) -> Heartbeat | None:
    heartbeat_schedule = settings.automations.heartbeat_schedule
    if heartbeat_schedule is None:
        return None
    return Heartbeat(
        automation_store,
        heartbeat_schedule,
        root / "HEARTBEAT.md",
        root / "heartbeat.json",
    )


def _acknowledgements(
    settings: CaraSettings, switchable_model: SwitchableModel
) -> SpokenAcknowledgements:
    language = settings.language
    acknowledgement_model = settings.llms.acknowledgements
    if acknowledgement_model is None:
        return SpokenAcknowledgements(
            switchable_model, language=language, steering_only=True
        )
    model = switchable_model.model_for(acknowledgement_model)
    return SpokenAcknowledgements(model, language=language)


def _speaker_identification(speakers: Path) -> SpeakerIdentification | None:
    # Recognizing who speaks needs speakers enrolled with the speakers CLI.
    if not (speakers / DATABASE_FILENAME).is_file():
        return None
    return SpeakerIdentification(speakers)


def _voice_recordings(settings: CaraSettings) -> VoiceRecordings | None:
    if settings.voice_recordings.endpoint is None:
        return None
    return VoiceRecordings(settings.voice_recordings)


def _barge_in(strategy: BargeInStrategy) -> Plugin:
    match strategy:
        case "speech":
            return InterruptOnSpeech()
        case "wake_word":
            return InterruptOnWakeWord()
