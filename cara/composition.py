import asyncio
import logging
from pathlib import Path

from cara.agent import CaraAgent
from cara.audio.plugin import BufferedAudio, Devices, LocalDevices
from cara.barge_in import InterruptOnSpeech
from cara.clock import Clock
from cara.echo_cancellation import EchoCancellation, EchoCancellationSettings
from cara.memory import Memory
from cara.speakers import SpeakerIdentification
from cara.speakers.recognizer import DATABASE_FILENAME
from cara.speech import SpeechToText, TextToSpeech
from cara.speech.deepgram import Deepgram
from cara.tool_workspace import ToolWorkspace, WorkspaceRuntime, WorkspaceTools
from cara.voice import SpokenConversation, VoiceTurns
from cara.wake_word import WakeWord, WakeWordActivation, WakeWordSettings
from cara.weather import Weather
from cara.web_search import WebSearch


def run_agent() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        agent = create_agent()
        asyncio.run(agent.run())
    except KeyboardInterrupt:
        pass


def create_agent() -> CaraAgent:
    device_factory = LocalDevices()
    devices = Devices(device_factory)
    echo_settings = EchoCancellationSettings()
    echo_cancellation = EchoCancellation(echo_settings)
    buffered_audio = BufferedAudio()
    deepgram = Deepgram(stt_model="flux-general-multi", tts_model="aura-2-viktoria-de")
    speech_to_text = SpeechToText()
    text_to_speech = TextToSpeech()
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
    web_search = WebSearch()
    weather = Weather()
    clock = Clock()
    memory_directory = Path.home() / ".cara" / "memory"
    memory = Memory(memory_directory)
    workspace_directory = Path.home() / ".cara" / "tools"
    tool_workspace = ToolWorkspace(workspace_directory)
    workspace_runtime = WorkspaceRuntime(tool_workspace)
    workspace_tools = WorkspaceTools(tool_workspace)

    runtime_plugins = [
        workspace_runtime,
        devices,
        echo_cancellation,
        buffered_audio,
        deepgram,
        speech_to_text,
        text_to_speech,
    ]
    speakers = Path.home() / ".cara" / "speakers"
    if (speakers / DATABASE_FILENAME).is_file():
        speaker_identification = SpeakerIdentification(speakers)
        runtime_plugins.append(speaker_identification)
    runtime_plugins.extend([conversation, activation, barge_in, turns])
    session_plugins = [web_search, weather, clock, memory, workspace_tools]
    return CaraAgent(
        "openai:gpt-4.1-mini",
        plugins=session_plugins,
        runtime_plugins=runtime_plugins,
    )
