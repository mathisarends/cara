import copy
from pathlib import Path

from harnessed import Plugin

from cara.chat import ChatOptions, ChatTerminal, TextChat
from cara.extras import Extra, installed
from cara.listening_history import ListeningHistory, ListeningSettings
from cara.llms import LlmSettings
from cara.settings import CaraSettings, load_settings
from cara.tracing import TracingSettings

from .automations import build_automation_plugins
from .conversations import build_conversations
from .devices import build_device_routing
from .home import build_home_channel
from .plugins import ChannelPlugins, present_plugins
from .voice import acknowledgements
from .workspace import ConversationWorkspace, build_workspace


def create_host() -> list[Plugin]:
    root = Path.home() / ".cara"
    settings = load_settings(root / "cara.yml")
    return _build_host(root, settings)


def create_chat_host(options: ChatOptions) -> list[Plugin]:
    settings = load_settings(options.home / "cara.yml")
    llms = settings.llms
    if options.model is not None:
        llms = LlmSettings(
            default=options.model,
            models=llms.models,
            service_tier=llms.service_tier,
        )
    tracing = TracingSettings(
        endpoint=settings.tracing.endpoint,
        project=f"{settings.tracing.project}-chat",
        turn_log=installed(Extra.TRACING),
    )
    chat_settings = copy.replace(settings, llms=llms, tracing=tracing, openai_live=None)
    return _build_host(options.home, chat_settings, chat=options)


def _build_host(
    root: Path, settings: CaraSettings, *, chat: ChatOptions | None = None
) -> list[Plugin]:
    workspace = build_workspace(root, settings)
    devices = build_device_routing(root, settings)
    automations = build_automation_plugins(
        root, settings, devices.rooms, enable_heartbeat=chat is None
    )
    conversations = build_conversations(
        settings, workspace, devices, automation_tools=automations.tools
    )
    if chat is None:
        channel = build_home_channel(settings, workspace, devices)
    else:
        channel = _chat_channel(chat, settings, workspace)
    listening = settings.listening_history
    if chat is not None or not installed(Extra.SPOTIFY):
        listening = ListeningSettings(spotify_poll_minutes=None)
    plugins: list[Plugin | None] = [
        conversations,
        *channel.services,
        *automations.host_plugins,
        devices.video.recording,
        ListeningHistory(workspace.listening_store, listening),
        channel.turns,
        workspace.tracing.runtime_tracer() if workspace.tracing is not None else None,
    ]
    return present_plugins(plugins)


def _chat_channel(
    options: ChatOptions, settings: CaraSettings, workspace: ConversationWorkspace
) -> ChannelPlugins:
    terminal = ChatTerminal(options.messages, interactive=options.interactive)
    turns = TextChat(
        terminal, request_path=options.home / "last-request.md", wait=options.wait
    )
    feedback = acknowledgements(settings, workspace.model)
    return ChannelPlugins((feedback,), turns)
