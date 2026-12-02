import asyncio
import logging
from pathlib import Path

from harnessed.context import Compaction, Context
from harnessed.plugins import Filesystem, LocalWorkspace

from cara.agent import CaraAgent
from cara.audio.plugin import BufferedAudio, Devices, LocalDevices
from cara.barge_in import InterruptOnSpeech
from cara.clock import Clock
from cara.commands import Commands
from cara.conversations import ConversationHistory, ConversationStore
from cara.echo_cancellation import EchoCancellation, EchoCancellationSettings
from cara.hue import HueActivity, HueSkills
from cara.memory import Memory
from cara.settings import load_settings
from cara.sonos import SonosSkills
from cara.speakers import SpeakerIdentification
from cara.speakers.recognizer import DATABASE_FILENAME
from cara.speech import SpeechToText, TextToSpeech
from cara.speech.deepgram import Deepgram
from cara.spotify import SpotifySkills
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
    cara_directory = Path.home() / ".cara"
    workspace = LocalWorkspace(root=cara_directory)
    filesystem = Filesystem()
    commands = Commands(programs=("hueify", "sonos", "spogo"))
    hue_skills = HueSkills()
    sonos_skills = SonosSkills()
    spotify_skills = SpotifySkills()
    memory = Memory(cara_directory)
    hue_activity = HueActivity(cara_directory / "hue.yaml")
    settings = load_settings(cara_directory / "cara.yml")
    conversation_store = ConversationStore(cara_directory / "conversations.sqlite3")
    conversation_history = ConversationHistory(conversation_store)
    compaction = Compaction(at=0.8)
    context = Context(max_tokens=64_000, compaction=compaction)

    runtime_plugins = [
        devices,
        echo_cancellation,
        buffered_audio,
        hue_activity,
        deepgram,
        speech_to_text,
        text_to_speech,
    ]
    speakers = cara_directory / "speakers"
    if (speakers / DATABASE_FILENAME).is_file():
        speaker_identification = SpeakerIdentification(speakers)
        runtime_plugins.append(speaker_identification)
    runtime_plugins.extend([conversation, activation, barge_in, turns])
    # Memory renders the editable workspace files, so it goes last: the stable
    # instructions before it stay a cacheable prompt prefix when a file changes.
    session_plugins = [
        web_search,
        weather,
        clock,
        workspace,
        filesystem,
        commands,
        hue_skills,
        sonos_skills,
        spotify_skills,
        conversation_history,
        memory,
    ]
    return CaraAgent(
        "openai:gpt-4.1-mini",
        plugins=session_plugins,
        runtime_plugins=runtime_plugins,
        context=context,
        conversation_store=conversation_store,
        conversation_settings=settings.conversations,
    )
