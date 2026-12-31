from harnessed import Agent, Limits, Plugin, Service
from harnessed.context import Compaction, Context

from cara.agent import ConversationHost, ProactivePrompts, ProgressUpdates, ToolLog
from cara.conversations import ConversationHistory, ConversationStore
from cara.llms import ModelSwitching
from cara.settings import CaraSettings, SettingsGuard
from cara.situation import Clock, SituationalAwareness
from cara.voice import RoomAnnouncements
from cara.voice.wording import Language, SpokenReplies
from cara.weather import Weather
from cara.websearch import WebSearch
from cara.workspace.memory import Memory

from .devices import DeviceRouting, device_tools
from .plugins import present_plugins
from .workspace import ConversationWorkspace


def build_conversation_host(
    settings: CaraSettings,
    workspace: ConversationWorkspace,
    devices: DeviceRouting,
    *,
    automation_tools: tuple[Plugin, ...],
    integration_tools: Plugin | None,
) -> ConversationHost:
    root = workspace.root
    situation = workspace.situation
    proactive_prompts = ProactivePrompts()
    instructions = None
    if devices.rooms is not None:
        instructions = devices.rooms.instructions(settings.audio.music_devices)
    compaction = Compaction(trigger=workspace.model.reaches_compaction)
    context = Context(compaction=compaction)

    plugins: list[Plugin | None] = [
        ToolLog(),
        SpokenReplies(),
        Language(settings.language),
        WebSearch(),
        Weather(settings.language),
        Clock(situation),
        SituationalAwareness(situation),
        *workspace.files.tools(),
        SettingsGuard(devices.settings_file, root),
        workspace.tracing.agent_tracer() if workspace.tracing is not None else None,
        ModelSwitching(workspace.model),
        *device_tools(devices),
        ProgressUpdates(),
        Service(ConversationStore, workspace.conversation_store),
        ConversationHistory(),
        *automation_tools,
        integration_tools,
        Service(ProactivePrompts, proactive_prompts),
        RoomAnnouncements(devices.rooms) if devices.rooms is not None else None,
        Memory(root),
    ]
    limits = Limits(default_steps=32)
    conversation_plugins = present_plugins(plugins)
    conversation_agent = Agent(
        model=workspace.model,
        instructions=instructions,
        context=context,
        limits=limits,
        plugins=conversation_plugins,
    )
    return ConversationHost(
        conversation_agent,
        proactive_prompts,
        conversation_store=workspace.conversation_store,
        conversation_settings=settings.conversation,
    )
