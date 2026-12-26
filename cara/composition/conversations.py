from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from harnessed import Agent, Limits, Plugin, Service
from harnessed.context import Compaction, Context
from harnessed.plugins import (
    FileTools,
    Introspection,
    LocalWorkspace,
    ShellTools,
    ToolOutputPreview,
)

from cara.agent import Conversations, ProactivePrompts, ToolLog
from cara.audio import OutputSwitching
from cara.extensions.bundles import BundleLibrary, Bundles
from cara.extensions.clock import Clock
from cara.extensions.guardrails import ReadBeforeOverwrite
from cara.extensions.hue import BeatSyncTools, HueBeatSync
from cara.extensions.language import Language
from cara.extensions.listening_history import ListeningStore, ListeningTools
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
from cara.threads import CONVERSATIONS_DATABASE, ThreadStore
from cara.voice import RoomAnnouncements, SpokenReplies

from .devices import DeviceRouting
from .plugins import present_plugins

if TYPE_CHECKING:
    from cara.extensions.camera import CameraRecording


@dataclass(frozen=True, slots=True)
class ConversationWorkspace:
    root: Path
    model: SwitchableModel
    threads: ThreadStore
    memory_notes: MemoryNotes
    skill_files: SkillFiles
    tracing: Tracing | None
    listening_store: ListeningStore
    camera_recording: CameraRecording | None
    camera_tools: Plugin | None
    beat_sync: HueBeatSync | None
    situation: Situation = field(default_factory=Situation)


def build_workspace(root: Path, settings: CaraSettings) -> ConversationWorkspace:
    thread_store = ThreadStore(root / CONVERSATIONS_DATABASE)
    llm_settings = settings.llms
    switchable_model = SwitchableModel(
        llm_settings.models,
        llm_settings.default,
        service_tier=llm_settings.service_tier,
    )
    memory_notes = MemoryNotes(root)
    skills_dir = root / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    skill_files = SkillFiles(skills_dir, root / "skill-review" / "versions")
    workspace_tracing = None
    if settings.tracing.enabled:
        require_extra(Extra.TRACING, "tracing")
        workspace_tracing = Tracing(settings.tracing, root / "traces")

    listening_store = ListeningStore(root / "listening.sqlite3")
    beat_sync = None
    if settings.hue_beatsync is not None:
        beat_sync = HueBeatSync(settings.hue_beatsync)
    camera_recording = None
    camera_tools = None
    if installed(Extra.CAMERA):
        from cara.extensions.camera import CameraRecording

        camera_recording = CameraRecording.create(settings.camera)
        camera_tools = camera_recording.tools()

    return ConversationWorkspace(
        root,
        switchable_model,
        thread_store,
        memory_notes,
        skill_files,
        workspace_tracing,
        listening_store,
        camera_recording,
        camera_tools,
        beat_sync,
    )


def build_conversations(
    settings: CaraSettings,
    workspace: ConversationWorkspace,
    devices: DeviceRouting,
    *,
    automation_tools: tuple[Plugin, ...],
) -> Conversations:
    root = workspace.root
    situation = workspace.situation
    proactive_prompts = ProactivePrompts()
    bundles_dir = root / "bundles"
    bundles_dir.mkdir(exist_ok=True)
    bundle_library = BundleLibrary(bundles_dir, root / "bundles.yaml")
    instructions = None
    if devices.rooms is not None:
        instructions = devices.rooms.instructions(settings.audio.music_devices)
    compaction = Compaction(trigger=workspace.model.reaches_compaction)
    context = Context(compaction=compaction)

    workspace_plugins: list[Plugin | None] = [
        Language(settings.language),
        WebSearch(),
        Weather(settings.language),
        Clock(situation),
        SituationalAwareness(situation),
        LocalWorkspace(root=root),
        FileTools(),
        ReadBeforeOverwrite(),
        ShellTools(),
        ToolOutputPreview(),
        Introspection(),
        WorkspaceSkills(workspace.skill_files, root),
        Bundles(bundle_library),
        Service(ListeningStore, workspace.listening_store),
        ListeningTools(),
        MemoryTool(workspace.memory_notes),
        SettingsGuard(devices.settings_file, root),
        workspace.tracing.agent_tracer() if workspace.tracing is not None else None,
    ]
    memory_plugin = Memory(root)
    limits = Limits(default_steps=32)
    plugins: list[Plugin | None] = [
        ToolLog(),
        SpokenReplies(),
        *workspace_plugins,
        ModelSwitching(workspace.model),
        WakeWordSwitching(devices.wake_word, devices.settings_file),
        OutputSwitching(devices.output, room_routing_enabled=devices.rooms is not None),
        ProgressUpdates(),
        workspace.camera_tools,
        BeatSyncTools(workspace.beat_sync) if workspace.beat_sync is not None else None,
        Service(ThreadStore, workspace.threads),
        ThreadHistory(),
        *automation_tools,
        Service(ProactivePrompts, proactive_prompts),
        RoomAnnouncements(devices.rooms) if devices.rooms is not None else None,
        memory_plugin,
    ]
    conversation_plugins = present_plugins(plugins)
    conversation_agent = Agent(
        model=workspace.model,
        instructions=instructions,
        context=context,
        limits=limits,
        plugins=conversation_plugins,
    )
    return Conversations(
        conversation_agent,
        proactive_prompts,
        thread_store=workspace.threads,
        thread_settings=settings.threads,
    )
