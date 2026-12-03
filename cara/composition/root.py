import asyncio
import logging

from harnessed.context import Compaction, Context

from cara.agent import CaraAgent

from .assistant import assistant
from .automations import automations
from .camera import camera
from .contribution import CaraPlugins
from .core import load_core
from .listening import listening
from .memory import memory
from .paths import CaraPaths
from .voice import voice
from .workspace import workspace


def run_agent() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        agent = create_agent()
        asyncio.run(agent.run())
    except KeyboardInterrupt:
        pass


def create_agent() -> CaraAgent:
    paths = CaraPaths.in_home()
    core = load_core(paths)
    contributions = [part(core) for part in _PARTS]
    plugins = CaraPlugins.merge(contributions)
    instructions = None
    if core.room_routing is not None:
        music_devices = core.settings.audio.music_devices
        instructions = core.room_routing.instructions(music_devices)
    # The model Cara currently runs on sets when to compact.
    compaction = Compaction(trigger=core.switchable_model.reaches_compaction)
    context = Context(compaction=compaction)
    return CaraAgent(
        core.switchable_model,
        plugins=plugins.conversation,
        task_plugins=plugins.task,
        instructions=instructions,
        runtime_plugins=plugins.runtime,
        proactive_prompts=core.proactive_prompts,
        context=context,
        thread_store=core.thread_store,
        thread_settings=core.settings.threads,
    )


# The parts Cara is made of. Their order is the order of the prompt, so memory,
# which changes, comes last.
_PARTS = (assistant, voice, camera, workspace, automations, listening, memory)
