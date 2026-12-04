import asyncio
import logging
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
from .extensions.skills import (
    SkillFiles,
    SkillReview,
    SkillReviewer,
    WorkspaceSkills,
)
from .extensions.sonos import SonosOutputFactory, SonosSettings
from .extensions.speakers import DATABASE_FILENAME, SpeakerIdentification
from .extensions.thread_history import ThreadHistory
from .extensions.tracing import Tracing
from .extensions.voice_recordings import VoiceRecordings, VoiceRecordingSettings
from .extensions.wake_word import WakeWord, WakeWordActivation, WakeWordSettings
from .extensions.weather import Weather
from .extensions.web_search import WebSearch
from .llms import ModelSwitching, SwitchableModel
from .settings import AnyAudioOutputSettings, BargeInStrategy, load_settings
from .situation import RoomRouting, Situation, SituationalAwareness
from .speech import SpeechToText, TextToSpeech
from .threads import ThreadStore
from .voice import (
    EarlyResponse,
    RoomAnnouncements,
    SpokenConversation,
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


def create_agent() -> CaraAgent:
    cara_directory = Path.home() / ".cara"
    settings = load_settings(cara_directory / "cara.yml")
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
    dreamer = Dreamer(thread_store, switchable_model, memory_notes, cara_directory)
    dreaming = Dreaming(dreamer, settings.dreaming, cara_directory / "dreaming.json")
    # Runtime plugins report into the situation; every conversation is shown it.
    situation = Situation()
    webcam = Webcam(settings.camera)
    # A recording outlives the session that started it, so Cara can watch
    # beyond the end of a voice conversation.
    recorder = Recorder(webcam, settings.camera.max_recording_seconds)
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
    # Skills are workspace folders that Cara maintains through skill_manage and
    # the background review. Harnessed rejects a missing skill folder, so an
    # empty workspace starts with an empty one.
    skills_directory = cara_directory / "skills"
    skills_directory.mkdir(parents=True, exist_ok=True)
    skill_files = SkillFiles(
        skills_directory, cara_directory / "skill-review" / "versions"
    )
    skill_reviewer = SkillReviewer(switchable_model, thread_store, skill_files)
    skill_review = SkillReview(
        skill_reviewer,
        thread_store,
        settings.skill_review,
        cara_directory / "skill-review" / "positions.json",
    )
    runtime_plugins.append(skill_review)
    listening_history = ListeningHistory(listening_store, settings.listening_history)
    runtime_plugins.append(listening_history)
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
    # The model Cara currently runs on sets when to compact.
    proactive_prompts = ProactivePrompts()
    if room_routing is not None:
        announcements = RoomAnnouncements(room_routing, proactive_prompts)
        session_plugins.append(announcements)
    if heartbeat is not None:
        heartbeat_tools = HeartbeatTools(heartbeat)
        session_plugins.append(heartbeat_tools)
    if settings.tracing.enabled:
        tracing = Tracing(settings.tracing, cara_directory / "traces")
        # Background tasks are traced too, as sessions of their own.
        agent_tracer = tracing.agent_tracer()
        session_plugins.append(agent_tracer)
        task_plugins.append(agent_tracer)
        # Voice turns and functions marked as traced outside the sessions.
        runtime_tracer = tracing.runtime_tracer()
        runtime_plugins.append(runtime_tracer)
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
    # Keep feedback on the same credentials as the configured startup model.
    provider = switchable_model.selected.model.partition(":")[0]
    for option in switchable_model.options:
        if option.model == f"{provider}:gpt-6-luna" and (
            not option.reasoning_efforts or "none" in option.reasoning_efforts
        ):
            luna = switchable_model.model_for(option.name)
            acknowledgements = SpokenAcknowledgements(luna, language=language)
            break
    else:
        acknowledgements = SpokenAcknowledgements(
            switchable_model, language=language, steering_only=True
        )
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
        Language(language),
        ModelSwitching(switchable_model),
        OutputSwitching(
            switchable_output, room_routing_enabled=room_routing is not None
        ),
        WebSearch(),
        Weather(),
        Clock(),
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
