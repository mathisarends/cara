import argparse
import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from tempfile import TemporaryDirectory

from harnessed import Agent, Plugin, Service, hook
from harnessed.openai_live import Voice

from cara import Conversation, ConversationHost, run_channels
from cara.agent import ProactivePrompts
from cara.audio import BufferedAudio, Devices
from cara.audio.local import LocalMicrophone
from cara.composition.devices import build_device_routing
from cara.composition.plugins import present_plugins
from cara.composition.workspace import build_workspace
from cara.settings import CaraSettings
from cara.voice import (
    Activation,
    ActivationSource,
    CollectVoiceInputs,
    ListenActivation,
    VoiceTurns,
    openai_live,
)
from cara.voice.barge_in import InterruptOnSpeech
from cara.voice.lifecycle import VoiceConversationEnded, VoiceLifecycleEvent
from cara.voice.wording import Language, SpokenReplies
from cara.workspace.memory import SOUL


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
    root: Path, settings: CaraSettings, session_id: str | None, *, persona: str
) -> None:
    workspace = build_workspace(root, settings)
    agent_plugins: list[Plugin] = [SpokenReplies(), Language(settings.language)]
    if persona:
        agent_plugins.append(Service(SOUL, persona))
    agent = Agent(model=workspace.model, instructions=persona, plugins=agent_plugins)
    if session_id is not None:
        conversation = Conversation(agent)
        result = await openai_live.attach_live(conversation, session_id)
        print(f"Call ended ({result.reason}).")
        return
    devices = build_device_routing(root, settings)
    prompts = ProactivePrompts()
    microphone = LocalMicrophone()
    plugins = [
        ConversationHost(agent, prompts),
        Devices({"local": microphone}, devices.output),
        BufferedAudio(),
        openai_live.OpenAILive(
            settings.openai_live, persona_key=SOUL, language=settings.language
        ),
        InterruptOnSpeech(),
        _OneConversation(),
        VoiceTurns(),
    ]
    host = present_plugins(plugins)
    await run_channels(host)


def _voice(value: str) -> Voice | openai_live.CustomVoice:
    if value.startswith("voice_"):
        return openai_live.CustomVoice(id=value)
    return Voice(value)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Try a paid GPT-Live call without home tools or history."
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
    parser.add_argument(
        "--soul", type=Path, help="send only this persona file to both models"
    )
    parser.add_argument("--voice", type=_voice, help="built-in voice or voice_... ID")
    parser.add_argument("--language", help="two-letter reply language, e.g. en or de")
    args = parser.parse_args()
    if args.attach is not None and any(
        (args.transport, args.soul, args.voice, args.language)
    ):
        parser.error("Call settings apply only to --microphone")
    persona = ""
    if args.soul is not None:
        try:
            persona = args.soul.expanduser().read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as error:
            parser.error(str(error))
    options = {"transport": args.transport, "voice": args.voice}
    live = openai_live.OpenAILiveSettings.model_validate(
        {key: value for key, value in options.items() if value is not None}
    )
    settings = CaraSettings(openai_live=live, language=args.language)
    logging.basicConfig(level=logging.INFO)
    with TemporaryDirectory() as directory:
        root = Path(directory)
        asyncio.run(_run(root, settings, args.attach, persona=persona))


if __name__ == "__main__":
    main()
