import argparse
import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from tempfile import TemporaryDirectory

from harnessed import Agent, Plugin, hook

from cara import Conversations, LiveThread, run_channels
from cara.agent import ProactivePrompts
from cara.audio import BufferedAudio, Devices
from cara.composition.conversations import build_workspace
from cara.composition.devices import build_device_routing
from cara.composition.plugins import present_plugins
from cara.composition.voice import voice_plugins
from cara.extensions import openai_live
from cara.extensions.barge_in import InterruptOnSpeech
from cara.extensions.local_audio import LocalMicrophone
from cara.extras import Extra, require_extra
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


async def _run(
    root: Path, transport: openai_live.LiveTransport, session_id: str | None
) -> None:
    live = openai_live.OpenAILiveSettings(transport=transport)
    settings = CaraSettings(openai_live=live)
    workspace = build_workspace(root, settings)
    agent = Agent(model=workspace.model)
    if session_id is not None:
        thread = LiveThread(agent)
        result = await openai_live.attach_live(thread, session_id)
        print(f"Call ended ({result.reason}).")
        return
    devices = build_device_routing(root, settings)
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
        description="Try a paid GPT-Live call without home tools or saved threads."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--microphone", action="store_true", help="send local audio to OpenAI"
    )
    mode.add_argument(
        "--attach", metavar="SESSION_ID", help="handle an existing call's delegations"
    )
    parser.add_argument(
        "--transport",
        type=openai_live.LiveTransport,
        choices=list(openai_live.LiveTransport),
        help="transport for --microphone (default: websocket)",
    )
    args = parser.parse_args()
    if args.attach is not None and args.transport is not None:
        parser.error("--transport applies only to --microphone")
    require_extra(Extra.OPENAI_LIVE, "GPT-Live")
    logging.basicConfig(level=logging.INFO)
    with TemporaryDirectory() as directory:
        root = Path(directory)
        transport = args.transport or openai_live.LiveTransport.WEBSOCKET
        asyncio.run(_run(root, transport, args.attach))


if __name__ == "__main__":
    main()
