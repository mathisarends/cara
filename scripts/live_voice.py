import argparse
import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from tempfile import TemporaryDirectory

from harnessed import Agent, Plugin, hook

from cara import Conversations, run_channels
from cara.agent import ProactivePrompts
from cara.audio import BufferedAudio, Devices
from cara.composition.conversations import build_workspace
from cara.composition.devices import build_device_routing
from cara.composition.plugins import present_plugins
from cara.composition.voice import voice_plugins
from cara.extensions.barge_in import InterruptOnSpeech
from cara.extensions.local_audio import LocalMicrophone
from cara.extensions.openai_live import OpenAILiveSettings
from cara.settings import CaraSettings
from cara.voice import (
    Activation,
    ActivationSource,
    CollectVoiceInputs,
    ListenActivation,
    VoiceTurns,
)
from cara.voice.lifecycle import VoiceConversationEnded, VoiceLifecycleEvent


class _OneConversation(Plugin, ActivationSource):
    def __init__(self) -> None:
        super().__init__()
        self._ended = asyncio.Event()

    @hook(CollectVoiceInputs)
    def _activate(self, event: CollectVoiceInputs) -> None:
        event.activations.append(self)

    async def activations(self) -> AsyncIterator[Activation]:
        print("Speak now. Leave a pause after Cara's reply to end the call.")
        yield ListenActivation()
        await self._ended.wait()

    @hook(VoiceLifecycleEvent)
    def _report(self, event: VoiceLifecycleEvent) -> None:
        print(event)
        if isinstance(event, VoiceConversationEnded):
            self._ended.set()


async def _run(root: Path) -> None:
    live = OpenAILiveSettings()
    settings = CaraSettings(openai_live=live)
    workspace = build_workspace(root, settings)
    devices = build_device_routing(root, settings)
    agent = Agent(model=workspace.model)
    prompts = ProactivePrompts()
    microphone = LocalMicrophone()
    plugins = [
        Conversations(agent, prompts),
        Devices({"local": microphone}, devices.output),
        BufferedAudio(),
        *voice_plugins(settings, workspace, devices, on_speech=None),
        InterruptOnSpeech(),
        _OneConversation(),
        VoiceTurns(),
    ]
    host = present_plugins(plugins)
    await run_channels(host)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Try one GPT-Live call using the default microphone and "
        "headphones. "
        "Sends audio to OpenAI and uses billable API calls. Uses no home "
        "tools or saved threads."
    )
    parser.add_argument(
        "--microphone", action="store_true", required=True, help="start the call"
    )
    parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    with TemporaryDirectory() as directory:
        root = Path(directory)
        asyncio.run(_run(root))


if __name__ == "__main__":
    main()
