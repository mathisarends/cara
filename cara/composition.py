import asyncio
import io
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from harnessed import Plugin
from harnessed.context import Compaction, Context
from harnessed.plugins import Filesystem, LocalWorkspace, Shell

from .agent import CaraAgent, ProactivePrompts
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
from .extensions.chat import (
    ChatOptions,
    ChatTerminal,
    EffectGate,
    EffectPolicy,
    TextChat,
    parse_chat_options,
    prepare_sandbox,
)
from .extensions.clock import Clock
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
    LocalOutputFactory,
    LocalOutputSettings,
)
from .extensions.memory import Dreamer, Dreaming, Memory, MemoryNotes, MemoryTool
from .extensions.progress_updates import ProgressUpdates
from .extensions.skills import (
    SkillFiles,
    SkillReview,
    SkillReviewer,
    WorkspaceSkills,
)
from .extensions.sonos import SonosOutputFactory, SonosSettings
from .extensions.speakers import DATABASE_FILENAME, SpeakerIdentification
from .extensions.thread_history import ThreadHistory
from .extensions.tracing import Tracing, TracingSettings
from .extensions.voice_recordings import VoiceRecordings, VoiceRecordingSettings
from .extensions.wake_word import WakeWord, WakeWordActivation, WakeWordSettings
from .extensions.weather import Weather
from .extensions.web_search import WebSearch
from .llms import LlmSettings, ModelSwitching, SwitchableModel
from .settings import (
    AnyAudioOutputSettings,
    BargeInStrategy,
    CaraSettings,
    load_settings,
)
from .situation import RoomRouting, Situation, SituationalAwareness
from .speech import SpeechToText, TextToSpeech
from .threads import ThreadStore
from .voice import (
    EarlyResponse,
    RoomAnnouncements,
    SpokenConversation,
    SpokenReplies,
    TurnTakingSettings,
    VoiceTurns,
)


def run_agent() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        agent = create_agent()
        asyncio.run(agent.run())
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
        agent = create_chat_agent(options)
        asyncio.run(agent.run())
    except KeyboardInterrupt:
        pass


def create_agent() -> CaraAgent:
    """Cara as she runs at home: listening, speaking and working in the background."""
    cara_directory = Path.home() / ".cara"
    settings = load_settings(cara_directory / "cara.yml")
    return _create_agent(cara_directory, settings)


def create_chat_agent(options: ChatOptions) -> CaraAgent:
    """Cara with her tools and prompts, talking in the terminal instead of aloud.

    Reminders, routines and background tasks run as at home. The nightly dream,
    the skill review and the Spotify archive do not.
    """
    settings = load_settings(options.home / "cara.yml")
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
    return _create_agent(options.home, chat_settings, chat=options)


def _create_agent(
    cara_directory: Path, settings: CaraSettings, *, chat: ChatOptions | None = None
) -> CaraAgent:
    thread_store = ThreadStore(cara_directory / "threads.sqlite3")
    automation_store = AutomationStore(cara_directory / "automations.sqlite3")
    # What the user played on Spotify, for Cara to look back on and learn the
    # user's taste from.
    listening_store = ListeningStore(cara_directory / "listening.sqlite3")
    scheduler = Scheduler(automation_store, settings.automations)
    heartbeat = None
    heartbeat_schedule = settings.automations.heartbeat_schedule
    if heartbeat_schedule is not None:
        heartbeat = Heartbeat(
            automation_store,
            heartbeat_schedule,
            cara_directory / "HEARTBEAT.md",
            cara_directory / "heartbeat.json",
        )
    switchable_model = SwitchableModel(settings.llms.models, settings.llms.default)
    output_factories = [
        _audio_output_factory(output_settings)
        for output_settings in settings.audio.outputs
    ]
    switchable_output = SwitchableOutput(output_factories, settings.audio.default)
    room_routing = None
    instructions = None
    if settings.rooms:
        room_routing = RoomRouting(
            settings.rooms,
            default_output=settings.audio.default,
            select_output=switchable_output.select,
        )
        music_devices = {}
        for output in settings.audio.outputs:
            if isinstance(output, SonosSettings):
                music_devices[output.name] = f"Sonos at {output.ip_address}"
            else:
                music_devices[output.name] = (
                    f"Spotify Connect device named {output.name}"
                )
        instructions = room_routing.instructions(music_devices)
    # Cara and her nightly dream change the memory files through the same notes,
    # so neither overwrites the other's changes.
    memory_notes = MemoryNotes(cara_directory)
    # Runtime plugins report into the situation; every conversation is shown it.
    situation = Situation()
    webcam = Webcam(settings.camera)
    # A recording outlives the session that started it, so Cara can watch
    # beyond the end of a voice conversation.
    recorder = Recorder(webcam, settings.camera.max_recording_seconds)
    # Skills are workspace folders that Cara maintains through skill_manage and
    # the background review. Harnessed rejects a missing skill folder, so an
    # empty workspace starts with an empty one.
    skills_directory = cara_directory / "skills"
    skills_directory.mkdir(parents=True, exist_ok=True)
    skill_files = SkillFiles(
        skills_directory, cara_directory / "skill-review" / "versions"
    )
    session_plugins = _session_plugins(
        cara_directory,
        thread_store,
        scheduler,
        switchable_model,
        switchable_output,
        skill_files=skill_files,
        memory_notes=memory_notes,
        listening_store=listening_store,
        webcam=webcam,
        recorder=recorder,
        language=settings.language,
        situation=situation,
        room_routing=room_routing,
    )
    # Room announcements and heartbeat tools join the conversation only.
    task_plugins = _task_plugins(session_plugins, scheduler)
    proactive_prompts = ProactivePrompts()
    if room_routing is not None:
        announcements = RoomAnnouncements(room_routing, proactive_prompts)
        session_plugins.append(announcements)
    if heartbeat is not None:
        heartbeat_tools = HeartbeatTools(heartbeat)
        session_plugins.append(heartbeat_tools)
    if chat is None:
        dreamer = Dreamer(thread_store, switchable_model, memory_notes, cara_directory)
        dreaming = Dreaming(
            dreamer, settings.dreaming, cara_directory / "dreaming.json"
        )
        runtime_plugins = _runtime_plugins(
            cara_directory,
            scheduler,
            dreaming,
            switchable_output,
            switchable_model,
            recorder=recorder,
            heartbeat=heartbeat,
            language=settings.language,
            microphone_indices=settings.audio.inputs,
            barge_in=settings.audio.barge_in,
            room_routing=room_routing,
            turn_taking=settings.turn_taking,
            voice_recordings=settings.voice_recordings,
        )
        skill_reviewer = SkillReviewer(switchable_model, thread_store, skill_files)
        skill_review = SkillReview(
            skill_reviewer,
            thread_store,
            settings.skill_review,
            cara_directory / "skill-review" / "positions.json",
        )
        runtime_plugins.append(skill_review)
        listening_history = ListeningHistory(
            listening_store, settings.listening_history
        )
        runtime_plugins.append(listening_history)
    else:
        terminal = ChatTerminal(chat.messages, interactive=chat.interactive)
        runtime_plugins = _chat_plugins(
            cara_directory,
            chat,
            terminal,
            thread_store,
            scheduler,
            listening_store=listening_store,
            recorder=recorder,
        )
        # The same short preamble as in a voice turn, while a lookup runs.
        acknowledgements = _acknowledgements(switchable_model, settings.language)
        runtime_plugins.append(acknowledgements)
        # A background task cannot ask the person at the terminal.
        task_policy = chat.effects
        if task_policy is EffectPolicy.ASK:
            task_policy = EffectPolicy.DENY
        session_gate = EffectGate(_HOME_EFFECTS, chat.effects, terminal)
        session_plugins.append(session_gate)
        task_gate = EffectGate(_HOME_EFFECTS, task_policy, terminal)
        task_plugins.append(task_gate)
    if settings.tracing.enabled:
        tracing = Tracing(settings.tracing, cara_directory / "traces")
        # Background tasks are traced too, as sessions of their own.
        agent_tracer = tracing.agent_tracer()
        session_plugins.append(agent_tracer)
        task_plugins.append(agent_tracer)
        # Voice turns and functions marked as traced outside the sessions.
        runtime_tracer = tracing.runtime_tracer()
        runtime_plugins.append(runtime_tracer)
    # The model Cara currently runs on sets when to compact.
    compaction = Compaction(trigger=switchable_model.reaches_compaction)
    context = Context(compaction=compaction)
    return CaraAgent(
        switchable_model,
        plugins=session_plugins,
        task_plugins=task_plugins,
        instructions=instructions,
        runtime_plugins=runtime_plugins,
        proactive_prompts=proactive_prompts,
        context=context,
        thread_store=thread_store,
        thread_settings=settings.threads,
    )


# Tools whose calls reach beyond Cara's directory into the home: any program,
# the camera, and the volume of real speakers.
_HOME_EFFECTS = (
    Shell.run_command,
    Camera.take_photo,
    Camera.start_recording,
    OutputSwitching.set_output_volume,
)


def _chat_plugins(
    cara_directory: Path,
    chat: ChatOptions,
    terminal: ChatTerminal,
    thread_store: ThreadStore,
    scheduler: Scheduler,
    *,
    listening_store: ListeningStore,
    recorder: Recorder,
) -> list[Plugin]:
    text_chat = TextChat(
        terminal,
        thread_store,
        request_path=cara_directory / "last-request.md",
        wait=chat.wait,
    )
    # The archive copied into the chat, without fetching new plays from Spotify.
    listening_settings = ListeningSettings(spotify_poll_minutes=None)
    return [
        # Due reminders and finished background tasks start turns in the chat.
        # The heartbeat's hourly checks stay off.
        Automations(scheduler),
        ListeningHistory(listening_store, listening_settings),
        CameraRecording(recorder),
        text_chat,
    ]


def _audio_output_factory(
    output_settings: AnyAudioOutputSettings,
) -> AudioOutputFactory:
    match output_settings:
        case LocalOutputSettings():
            return LocalOutputFactory(output_settings)
        case SonosSettings():
            return SonosOutputFactory(output_settings)


def _runtime_plugins(
    cara_directory: Path,
    scheduler: Scheduler,
    dreaming: Dreaming,
    switchable_output: SwitchableOutput,
    switchable_model: SwitchableModel,
    *,
    recorder: Recorder,
    heartbeat: Heartbeat | None,
    language: str | None,
    microphone_indices: dict[str, int | None],
    barge_in: BargeInStrategy,
    room_routing: RoomRouting | None,
    turn_taking: TurnTakingSettings,
    voice_recordings: VoiceRecordingSettings,
) -> list[Plugin]:
    microphone_factories = {
        name: LocalMicrophone(index) for name, index in microphone_indices.items()
    }
    device_factory = SwitchableOutputDevices(microphone_factories, switchable_output)
    echo_settings = EchoCancellationSettings()
    # Flux reports a likely end of turn only when something responds to it early.
    likely_end_confidence = None
    if turn_taking.early_response is not EarlyResponse.OFF:
        likely_end_confidence = turn_taking.likely_end_confidence
    plugins: list[Plugin] = [
        Devices(device_factory),
        EchoCancellation(echo_settings),
        BufferedAudio(),
        Earcons(),
        HueActivity(cara_directory / "hue.yaml"),
        Deepgram(
            stt_model="flux-general-multi",
            tts_model="aura-2-viktoria-de",
            eot_threshold=turn_taking.end_confidence,
            eager_eot_threshold=likely_end_confidence,
        ),
        SpeechToText(),
        TextToSpeech(),
    ]
    acknowledgements = _acknowledgements(switchable_model, language)
    plugins.append(acknowledgements)
    speakers = cara_directory / "speakers"
    if (speakers / DATABASE_FILENAME).is_file():
        speaker_identification = SpeakerIdentification(speakers)
        plugins.append(speaker_identification)
    if voice_recordings.endpoint is not None:
        recordings = VoiceRecordings(voice_recordings)
        plugins.append(recordings)

    wake_word_settings = WakeWordSettings(wake_word=WakeWord.HEY_MYCROFT)
    return [
        *plugins,
        SpokenConversation(
            speech_start_timeout_seconds=8.0,
            early_response=turn_taking.early_response,
        ),
        WakeWordActivation(wake_word_settings),
        _barge_in_plugin(barge_in),
        Automations(scheduler, heartbeat),
        dreaming,
        CameraRecording(recorder),
        VoiceTurns(max_echo_confidence=0.5, room_routing=room_routing),
    ]


def _acknowledgements(
    switchable_model: SwitchableModel, language: str | None
) -> SpokenAcknowledgements:
    # Keep feedback on the same credentials as the configured startup model.
    provider = switchable_model.selected.model.partition(":")[0]
    for option in switchable_model.options:
        if option.model == f"{provider}:gpt-6-luna" and (
            not option.reasoning_efforts or "none" in option.reasoning_efforts
        ):
            luna = switchable_model.model_for(option.name)
            return SpokenAcknowledgements(luna, language=language)
    return SpokenAcknowledgements(
        switchable_model, language=language, steering_only=True
    )


def _barge_in_plugin(strategy: BargeInStrategy) -> Plugin:
    match strategy:
        case "speech":
            return InterruptOnSpeech(
                min_level_dbfs=-45.0,
                min_speech_probability=0.6,
                min_speech_seconds=0.35,
                max_echo_confidence=0.5,
            )
        case "wake_word":
            return InterruptOnWakeWord()


def _session_plugins(
    cara_directory: Path,
    thread_store: ThreadStore,
    scheduler: Scheduler,
    switchable_model: SwitchableModel,
    switchable_output: SwitchableOutput,
    *,
    skill_files: SkillFiles,
    memory_notes: MemoryNotes,
    listening_store: ListeningStore,
    webcam: Webcam,
    recorder: Recorder,
    language: str | None,
    situation: Situation,
    room_routing: RoomRouting | None,
) -> list[Plugin]:
    # Bundles package skills, MCP servers and plugins that Cara can enable
    # while she runs; the enabled ones return in every conversation.
    bundles_directory = cara_directory / "bundles"
    bundles_directory.mkdir(exist_ok=True)
    bundle_library = BundleLibrary(bundles_directory, cara_directory / "bundles.yaml")
    return [
        SpokenReplies(),
        Language(language),
        ModelSwitching(switchable_model),
        OutputSwitching(
            switchable_output, room_routing_enabled=room_routing is not None
        ),
        WebSearch(),
        Weather(language),
        Clock(situation),
        SituationalAwareness(situation),
        ProgressUpdates(),
        Camera(webcam, recorder),
        LocalWorkspace(root=cara_directory),
        Filesystem(),
        ReadBeforeOverwrite(),
        # Runs any program, as Hermes Agent's terminal does.
        Shell(),
        WorkspaceSkills(skill_files, cara_directory),
        Bundles(bundle_library),
        ThreadHistory(thread_store),
        AutomationTools(scheduler, room_routing),
        AlarmTools(scheduler, room_routing),
        ListeningTools(listening_store),
        MemoryTool(memory_notes),
        # Keep the stable prompt prefix cacheable when a workspace file changes.
        Memory(cara_directory),
    ]


def _task_plugins(session_plugins: list[Plugin], scheduler: Scheduler) -> list[Plugin]:
    # A background task researches and works in the workspace. It gets none of
    # the tools that act on the conversation it left: switching the model or
    # the speaker, the camera, starting a new thread, and scheduling or
    # handing off further work. It reaches the user only with a question.
    conversation_only = (
        ModelSwitching,
        OutputSwitching,
        ProgressUpdates,
        Camera,
        ThreadHistory,
        AutomationTools,
        AlarmTools,
    )
    task_plugins = [
        plugin
        for plugin in session_plugins
        if not isinstance(plugin, conversation_only)
    ]
    task_questions = TaskQuestions(scheduler)
    task_plugins.append(task_questions)
    return task_plugins
