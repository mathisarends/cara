import asyncio
import logging
from pathlib import Path
from typing import Literal

from harnessed.kernel import PluginBase

from cara.agent import CaraAgent
from cara.clock import Clock
from cara.memory import memory_plugins
from cara.terminal import Terminal
from cara.weather import Weather
from cara.web_search import WebSearch


def run_agent(interface: Literal["voice", "text"] = "voice") -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        agent = create_agent(interface)
        asyncio.run(agent.run())
    except KeyboardInterrupt:
        pass


def create_agent(interface: Literal["voice", "text"] = "voice") -> CaraAgent:
    plugins: list[PluginBase]
    if interface == "text":
        terminal = Terminal()
        plugins = [terminal]
    else:
        plugins = _voice_plugins()

    web_search = WebSearch()
    weather = Weather()
    clock = Clock()
    memory_directory = Path.home() / ".cara" / "memory"
    workspace, memory = memory_plugins(memory_directory)
    plugins.extend((web_search, weather, clock, workspace, memory))
    return CaraAgent("openai:gpt-4.1-mini", plugins=plugins)


def _voice_plugins() -> list[PluginBase]:
    from cara.audio.plugin import BufferedAudio, Devices, LocalDevices
    from cara.barge_in import InterruptOnSpeech
    from cara.echo_cancellation import EchoCancellation, EchoCancellationSettings
    from cara.speech.deepgram import DeepgramRecognition, DeepgramSynthesis
    from cara.voice import SpokenConversation, VoiceTurns
    from cara.wake_word import WakeWord, WakeWordActivation, WakeWordSettings

    device_factory = LocalDevices()
    devices = Devices(device_factory)
    echo_settings = EchoCancellationSettings()
    echo_cancellation = EchoCancellation(echo_settings)
    buffered_audio = BufferedAudio()
    recognition = DeepgramRecognition(model="flux-general-multi")
    synthesis = DeepgramSynthesis(model="aura-2-viktoria-de")
    conversation = SpokenConversation(speech_start_timeout=8.0)
    wake_word_settings = WakeWordSettings(wake_word=WakeWord.HEY_MYCROFT)
    activation = WakeWordActivation(wake_word_settings)
    barge_in = InterruptOnSpeech(
        min_level_dbfs=-45.0,
        min_speech_probability=0.6,
        min_speech_seconds=0.35,
        max_echo_confidence=0.5,
    )
    turns = VoiceTurns(max_echo_confidence=0.5)
    return [
        devices,
        echo_cancellation,
        buffered_audio,
        recognition,
        synthesis,
        conversation,
        activation,
        barge_in,
        turns,
    ]
