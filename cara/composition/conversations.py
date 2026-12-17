from dataclasses import dataclass
from pathlib import Path

from harnessed import Agent, Plugin, StepLimit
from harnessed.context import Compaction, Context
from harnessed.plugins import (
    Filesystem,
    Introspection,
    LocalWorkspace,
    Shell,
    ToolOutputPreview,
)

from cara.agent import Conversations, ToolLog
from cara.audio import OutputSwitching
from cara.extensions.bundles import BundleLibrary, Bundles
from cara.extensions.clock import Clock
from cara.extensions.guardrails import ReadBeforeOverwrite
from cara.extensions.language import Language
from cara.extensions.listening_history import ListeningTools
from cara.extensions.memory import Memory, MemoryNotes, MemoryTool
from cara.extensions.progress_updates import ProgressUpdates
from cara.extensions.skills import SkillFiles, WorkspaceSkills
from cara.extensions.thread_history import ThreadHistory
from cara.extensions.tracing import Tracing
from cara.extensions.wake_word import WakeWordSwitching
from cara.extensions.weather import Weather
from cara.extensions.web_search import WebSearch
from cara.extras import Extra, installed, require_extra
from cara.llms import ModelSwitching, SwitchableModel
from cara.settings import CaraSettings, SettingsGuard
from cara.situation import Situation, SituationalAwareness
from cara.threads import ThreadStore
from cara.voice import RoomAnnouncements, SpokenReplies

from .devices import DeviceRouting
from .plugins import present_plugins


@dataclass(frozen=True, slots=True)
class ConversationWorkspace:
    root: Path
    model: SwitchableModel
    threads: ThreadStore
    memory_notes: MemoryNotes
    skill_files: SkillFiles
    tracing: Tracing | None


def build_workspace(root: Path, settings: CaraSettings) -> ConversationWorkspace:
    thread_store = ThreadStore(root / "threads.sqlite3")
    llm_settings = settings.llms
    switchable_model = SwitchableModel(
        llm_settings.models,
        llm_settings.default,
        service_tier=llm_settings.service_tier,
    )
    # Cara and her nightly dream change the memory files through the same notes,
    # so neither overwrites the other's changes.
    memory_notes = MemoryNotes(root)
    # Skills are workspace folders that Cara maintains through skill_manage and
    # the background review. Harnessed rejects a missing skill folder, so an
    # empty workspace starts with an empty one.
    skills_dir = root / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    skill_files = SkillFiles(skills_dir, root / "skill-review" / "versions")
    workspace_tracing = None
    if settings.tracing.enabled:
        require_extra(Extra.TRACING, "tracing")
        workspace_tracing = Tracing(settings.tracing, root / "traces")

    return ConversationWorkspace(
        root,
        switchable_model,
        thread_store,
        memory_notes,
        skill_files,
        workspace_tracing,
    )


def build_conversations(
    settings: CaraSettings,
    workspace: ConversationWorkspace,
    devices: DeviceRouting,
    automation_tools: tuple[Plugin, ...],
) -> Conversations:
    root = workspace.root
    situation = Situation()
    # Bundles package skills, MCP servers and plugins that Cara can enable
    # while she runs; the enabled ones return in every conversation.
    bundles_dir = root / "bundles"
    bundles_dir.mkdir(exist_ok=True)
    bundle_library = BundleLibrary(bundles_dir, root / "bundles.yaml")
    instructions = None
    if devices.rooms is not None:
        instructions = devices.rooms.instructions(settings.audio.music_devices)
    # The model Cara currently runs on sets when to compact.
    compaction = Compaction(trigger=workspace.model.reaches_compaction)
    context = Context(compaction=compaction)

    # Tools for the workspace and the world around Cara.
    workspace_plugins: list[Plugin | None] = [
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
        ToolOutputPreview(),
        Introspection(),
        WorkspaceSkills(workspace.skill_files, root),
        Bundles(bundle_library),
        ListeningTools(),
        MemoryTool(workspace.memory_notes),
        SettingsGuard(devices.settings_file, root),
        workspace.tracing.agent_tracer() if workspace.tracing is not None else None,
    ]
    # The memory files change, so they come last and keep the prompt before
    # them cacheable.
    memory_plugin = Memory(root)
    step_limit = StepLimit(max_steps=32)
    plugins: list[Plugin | None] = [
        step_limit,
        ToolLog(),
        # Everything the conversation says is read out.
        SpokenReplies(),
        *workspace_plugins,
        ModelSwitching(workspace.model),
        WakeWordSwitching(devices.wake_word, devices.settings_file),
        OutputSwitching(devices.output, room_routing_enabled=devices.rooms is not None),
        ProgressUpdates(),
        _camera(),
        ThreadHistory(),
        *automation_tools,
        RoomAnnouncements(devices.rooms) if devices.rooms is not None else None,
        memory_plugin,
    ]
    conversation_plugins = present_plugins(plugins)
    conversation_agent = Agent(
        model=workspace.model,
        instructions=instructions,
        context=context,
        plugins=conversation_plugins,
    )
    return Conversations(
        conversation_agent,
        thread_store=workspace.threads,
        thread_settings=settings.threads,
    )


def _camera() -> Plugin | None:
    # The camera tools look through the camera the host's CameraRecording
    # opens, which needs the "camera" extra.
    if not installed(Extra.CAMERA):
        return None
    from cara.extensions.camera import Camera

    return Camera()
