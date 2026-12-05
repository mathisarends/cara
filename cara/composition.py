import asyncio
import io
import logging
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from harnessed import Agent, Host, Plugin, StepLimit
from harnessed.context import Compaction, Context
from harnessed.plugins import Filesystem, LocalWorkspace, Shell

from .agent import Conversations, run_channels
from .audio import (
    AudioInput,
    BufferedAudio,
    Devices,
    OutputSwitching,
    Speaker,
    SwitchableOutput,
)
from .extensions.acknowledgement_clips import (
    AcknowledgementClips,
    packaged_phrases,
    voice_name,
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
)
from .extensions.barge_in import InterruptOnSpeech, InterruptOnWakeWord
from .extensions.bundles import BundleLibrary, Bundles
from .extensions.camera import Camera, CameraRecording
from .extensions.chat import (
    ChatOptions,
    ChatTerminal,
    TextChat,
    parse_chat_options,
    prepare_sandbox,
)
from .extensions.clock import Clock
from .extensions.codex import CodexTasks
from .extensions.deepgram import Deepgram
from .extensions.earcons import Earcons
from .extensions.echo_cancellation import EchoCancellation, EchoCancellationSettings
from .extensions.guardrails import ReadBeforeOverwrite
from .extensions.hue import HueActivity
from .extensions.language import Language
from .extensions.listening_history import (
    ListeningHistory,
    ListeningSettings,
    ListeningStore,
    ListeningTools,
)
from .extensions.local_audio import (
    LocalMicrophone,
    LocalOutputSettings,
    LocalSpeaker,
)
from .extensions.memory import Dreamer, Dreaming, Memory, MemoryNotes, MemoryTool
from .extensions.nodes import (
    NodeHub,
    NodeServer,
    NodeSpeakerSettings,
    RemoteMicrophone,
    RemoteSpeaker,
)
from .extensions.progress_updates import ProgressUpdates
from .extensions.skills import SkillFiles, SkillReview, SkillReviewer, WorkspaceSkills
from .extensions.sonos import SonosSettings, SonosSpeaker
from .extensions.speakers import DATABASE_FILENAME, SpeakerIdentification
from .extensions.thread_continuation import ThreadContinuationJudge
from .extensions.thread_history import ThreadHistory
from .extensions.tracing import Tracing, TracingSettings
from .extensions.voice_recordings import VoiceRecordings
from .extensions.wake_word import (
    SwitchableWakeWord,
    WakeWordActivation,
    WakeWordSwitching,
)
from .extensions.weather import Weather
from .extensions.web_search import WebSearch
from .llms import LlmSettings, ModelSwitching, SwitchableModel
from .settings import (
    AnyAudioOutputSettings,
    BargeInStrategy,
    CaraSettings,
    MicrophoneSource,
    load_settings,
)
from .settings_file import SettingsFile, SettingsGuard, SettingsReload
from .situation import RoomRouting, Situation, SituationalAwareness
from .speech import SpeechToText, TextToSpeech
from .threads import ThreadStore
from .voice import RoomAnnouncements, SpokenConversation, SpokenReplies, VoiceTurns


def run_agent() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        host = create_host()
        asyncio.run(run_channels(host))
    except KeyboardInterrupt:
        pass


def run_chat(argv: Sequence[str]) -> None:
    """Chat with Cara in the terminal, in a directory seeded from her real one."""
    options = parse_chat_options(argv)
    # German text has to survive pipes as well as the console.
    for stream in (sys.stdin, sys.stdout):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    try:
        seeded = prepare_sandbox(options.source, options.home, reset=options.reset)
    except ValueError as error:
        sys.exit(str(error))
    if seeded:
        print(f"Seeded {options.home} from {options.source}")
    # Tool failures and warnings go to a log, so the terminal shows the conversation.
    log_path = options.home / "chat.log"
    logging.basicConfig(filename=log_path, encoding="utf-8", level=logging.INFO)
    try:
        host = create_chat_host(options)
        asyncio.run(run_channels(host))
    except KeyboardInterrupt:
        pass


def create_host() -> Host:
    """Cara as she runs at home: listening, speaking and working in the background."""
    root = Path.home() / ".cara"
    settings = load_settings(root / "cara.yml")
    core = _core(root, settings)
    turn_taking = settings.turn_taking

    microphones = {
        name: _microphone(name, source, core.node_hub)
        for name, source in settings.audio.inputs.items()
    }
    echo_settings = EchoCancellationSettings()
    dreamer = Dreamer(
        core.thread_store, core.switchable_model, core.memory_notes, root
    )
    skill_reviewer = SkillReviewer(
        core.switchable_model, core.thread_store, core.skill_files
    )

    # The host runs as long as Cara does: her conversations, devices, voice
    # and background jobs. Every session opens on it.
    host_plugins = _present(
        # Ahead of the conversations, which it would restart by arriving later.
        _thread_continuation(settings, core.switchable_model),
        core.conversations,
        # Nodes join once the hub listens; their devices exist from the start.
        NodeServer(core.node_hub) if settings.nodes.tokens else None,
        Devices(microphones, core.switchable_output),
        EchoCancellation(echo_settings),
        BufferedAudio(),
        Earcons(sounds_dir=root / "sounds"),
        HueActivity(root / "hue.yaml"),
        Deepgram(
            stt_model=settings.deepgram.stt_model,
            tts_model=settings.deepgram.tts_model,
            language_hints=settings.deepgram.stt_languages,
            eot_threshold=turn_taking.end_confidence,
            eager_eot_threshold=turn_taking.likely_end_threshold,
        ),
        SpeechToText(),
        TextToSpeech(voice_effect=settings.voice_effect),
        _acknowledgements(settings, core.switchable_model, root),
        _speaker_identification(root / "speakers"),
        _voice_recordings(settings),
        SpokenConversation(
            turn_taking.speech_start_timeout_seconds,
            early_response=turn_taking.early_response,
        ),
        WakeWordActivation(core.switchable_wake_word),
        # Applies changes to cara.yml made outside Cara, such as in an editor.
        SettingsReload(core.settings_file),
        _barge_in(settings.audio.barge_in),
        Automations(core.scheduler, core.heartbeat),
        Dreaming(dreamer, settings.dreaming, root / "dreaming.json"),
        CameraRecording(settings.camera),
        VoiceTurns(room_routing=core.room_routing),
        SkillReview(
            skill_reviewer,
            settings.skill_review,
            root / "skill-review" / "positions.json",
        ),
        ListeningHistory(core.listening_store, settings.listening_history),
        # Voice turns and functions marked as traced outside the sessions.
        core.runtime_tracer,
    )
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
    # Every chat turn is traced, in a Phoenix project apart from the voice turns.
    tracing = TracingSettings(
        endpoint=settings.tracing.endpoint,
        project=f"{settings.tracing.project}-chat",
        turn_log=True,
    )
    chat_settings = settings.model_copy(update={"llms": llms, "tracing": tracing})
    terminal = ChatTerminal(options.messages, interactive=options.interactive)
    core = _core(root, chat_settings, chat=options)
    text_chat = TextChat(
        terminal, request_path=root / "last-request.md", wait=options.wait
    )
    # The archive copied into the chat, without fetching new plays from Spotify.
    listening_settings = ListeningSettings(spotify_poll_minutes=None)
    host_plugins = _present(
        _thread_continuation(chat_settings, core.switchable_model),
        core.conversations,
        _acknowledgements(chat_settings, core.switchable_model, root),
        # Due reminders and finished background tasks start turns in the chat.
        Automations(core.scheduler),
        CameraRecording(chat_settings.camera),
        ListeningHistory(core.listening_store, listening_settings),
        text_chat,
        core.runtime_tracer,
    )
    return Host(host_plugins)


@dataclass(frozen=True, slots=True)
class _Core:
    """What every channel shares: the conversations and their collaborators."""

    conversations: Conversations
    switchable_model: SwitchableModel
    switchable_output: SwitchableOutput
    switchable_wake_word: SwitchableWakeWord
    settings_file: SettingsFile
    node_hub: NodeHub
    room_routing: RoomRouting | None
    thread_store: ThreadStore
    scheduler: Scheduler
    heartbeat: Heartbeat | None
    listening_store: ListeningStore
    memory_notes: MemoryNotes
    skill_files: SkillFiles
    runtime_tracer: Plugin | None


def _core(
    root: Path,
    settings: CaraSettings,
    *,
    chat: ChatOptions | None = None,
) -> _Core:
    # Collaborators that several plugins share.
    thread_store = ThreadStore(root / "threads.sqlite3")
    switchable_model = SwitchableModel(settings.llms.models, settings.llms.default)
    # Other devices join Cara through the hub with their microphone and speaker.
    node_hub = NodeHub(settings.nodes)
    speakers = [
        _speaker(output_settings, node_hub)
        for output_settings in settings.audio.outputs
    ]
    switchable_output = SwitchableOutput(speakers, settings.audio.default)
    # The wake word changes while Cara runs, through her tool or cara.yml.
    switchable_wake_word = SwitchableWakeWord(settings.wake_word)
    settings_file = SettingsFile(
        root / "cara.yml",
        listeners=[lambda changed: switchable_wake_word.apply(changed.wake_word)],
    )
    room_routing = _room_routing(settings, switchable_output)
    automation_store = AutomationStore(root / "automations.sqlite3")
    # Background tasks run on Codex, in folders and worktrees of their own.
    codex_tasks = CodexTasks(settings.codex, root / "codex")
    scheduler = Scheduler(
        automation_store, settings.automations, task_workers=codex_tasks
    )
    # A chat leaves the hourly heartbeat checks to Cara at home.
    heartbeat = None if chat is not None else _heartbeat(settings, automation_store, root)
    listening_store = ListeningStore(root / "listening.sqlite3")
    # Runtime plugins report into the situation; every conversation is shown it.
    situation = Situation()
    # Cara and her nightly dream change the memory files through the same notes,
    # so neither overwrites the other's changes.
    memory_notes = MemoryNotes(root)
    # Skills are workspace folders that Cara maintains through skill_manage and
    # the background review. Harnessed rejects a missing skill folder, so an
    # empty workspace starts with an empty one.
    skills = root / "skills"
    skills.mkdir(parents=True, exist_ok=True)
    skill_files = SkillFiles(skills, root / "skill-review" / "versions")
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

    # Tools for the workspace and the world around Cara.
    workspace = _present(
        Language(settings.language),
        WebSearch(),
        Weather(settings.language),
        Clock(situation),
        SituationalAwareness(situation),
        LocalWorkspace(root=root),
        Filesystem(),
        ReadBeforeOverwrite(),
        # Runs any program, as Hermes Agent's terminal does.
        Shell(),
        WorkspaceSkills(skill_files, root),
        Bundles(bundle_library),
        ListeningTools(),
        MemoryTool(memory_notes),
        SettingsGuard(settings_file, root),
        tracing.agent_tracer() if tracing is not None else None,
    )
    # The memory files change, so they come last and keep the prompt before
    # them cacheable.
    memory = Memory(root)
    step_limit = StepLimit(max_steps=32)
    conversation_plugins = _present(
        step_limit,
        # Everything the conversation says is read out.
        SpokenReplies(),
        *workspace,
        ModelSwitching(switchable_model),
        WakeWordSwitching(switchable_wake_word, settings_file),
        OutputSwitching(
            switchable_output, room_routing_enabled=room_routing is not None
        ),
        ProgressUpdates(),
        Camera(),
        ThreadHistory(),
        AutomationTools(room_routing, workspaces=codex_tasks.workspaces),
        AlarmTools(room_routing),
        HeartbeatTools() if heartbeat is not None else None,
        RoomAnnouncements(room_routing) if room_routing is not None else None,
        memory,
    )
    conversation = Agent(
        model=switchable_model,
        instructions=instructions,
        context=context,
        plugins=conversation_plugins,
    )
    conversations = Conversations(
        conversation,
        thread_store=thread_store,
        thread_settings=settings.threads,
    )
    return _Core(
        conversations=conversations,
        switchable_model=switchable_model,
        switchable_output=switchable_output,
        switchable_wake_word=switchable_wake_word,
        settings_file=settings_file,
        node_hub=node_hub,
        room_routing=room_routing,
        thread_store=thread_store,
        scheduler=scheduler,
        heartbeat=heartbeat,
        listening_store=listening_store,
        memory_notes=memory_notes,
        skill_files=skill_files,
        runtime_tracer=tracing.runtime_tracer() if tracing is not None else None,
    )


def _present(*plugins: Plugin | None) -> list[Plugin]:
    # Optional plugins are None when cara.yml or the workspace leaves them out.
    return [plugin for plugin in plugins if plugin is not None]


def _microphone(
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
    settings: CaraSettings, switchable_model: SwitchableModel, root: Path
) -> Plugin:
    language = settings.language
    acknowledgements = settings.acknowledgements
    if acknowledgements is None:
        return SpokenAcknowledgements(
            switchable_model, language=language, steering_only=True
        )
    model = switchable_model.model_for(acknowledgements.model)
    match acknowledgements.style:
        case "phrased":
            return SpokenAcknowledgements(model, language=language)
        case "clips":
            phrases = acknowledgements.phrases
            if phrases is None:
                phrases = packaged_phrases(language)
            if phrases is None:
                raise ValueError(f"No acknowledgement phrases for {language!r}")
            # Speech of one voice must never play in another, so each has its own.
            voice = voice_name(settings.deepgram.tts_model, settings.voice_effect)
            cache_dir = root / "acknowledgement-clips"
            return AcknowledgementClips(model, phrases, cache_dir, voice=voice)


def _thread_continuation(
    settings: CaraSettings, switchable_model: SwitchableModel
) -> ThreadContinuationJudge | None:
    thread_continuation = settings.thread_continuation
    if thread_continuation is None:
        return None
    model = switchable_model.model_for(thread_continuation.model)
    ask_after = timedelta(minutes=thread_continuation.ask_after_minutes)
    return ThreadContinuationJudge(model, ask_after=ask_after)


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
