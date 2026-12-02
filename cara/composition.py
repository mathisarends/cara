import asyncio
import logging
from pathlib import Path

from harnessed import Plugin
from harnessed.context import Compaction, Context
from harnessed.plugins import Filesystem, LocalWorkspace

from cara.core.agent import CaraAgent
from cara.core.audio.plugin import BufferedAudio, Devices
from cara.core.speech import SpeechToText, TextToSpeech
from cara.core.threads import ThreadStore
from cara.core.voice import SpokenConversation, VoiceTurns
from cara.extensions.barge_in import InterruptOnSpeech
from cara.extensions.clock import Clock
from cara.extensions.commands import Commands
from cara.extensions.deepgram import Deepgram
from cara.extensions.echo_cancellation import EchoCancellation, EchoCancellationSettings
from cara.extensions.hue import HueActivity, HueSkills
from cara.extensions.local_audio import LocalDevices
from cara.extensions.memory import Memory
from cara.extensions.sonos import SonosSkills
from cara.extensions.speakers import SpeakerIdentification
from cara.extensions.speakers.recognizer import DATABASE_FILENAME
from cara.extensions.spotify import SpotifySkills
from cara.extensions.thread_history import ThreadHistory
from cara.extensions.wake_word import WakeWord, WakeWordActivation, WakeWordSettings
from cara.extensions.weather import Weather
from cara.extensions.web_search import WebSearch
from cara.settings import load_settings


def run_agent() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        agent = create_agent()
        asyncio.run(agent.run())
    except KeyboardInterrupt:
        pass


def create_agent() -> CaraAgent:
    cara_directory = Path.home() / ".cara"
    settings = load_settings(cara_directory / "cara.yml")
    thread_store = ThreadStore(cara_directory / "threads.sqlite3")
    runtime_plugins = _runtime_plugins(cara_directory)
    session_plugins = _session_plugins(cara_directory, thread_store)
    compaction = Compaction(at=0.8)
    context = Context(max_tokens=64_000, compaction=compaction)
    return CaraAgent(
        "openai:gpt-4.1-mini",
        plugins=session_plugins,
        runtime_plugins=runtime_plugins,
        context=context,
        thread_store=thread_store,
        thread_settings=settings.threads,
    )


def _runtime_plugins(cara_directory: Path) -> list[Plugin]:
    device_factory = LocalDevices()
    echo_settings = EchoCancellationSettings()
    plugins: list[Plugin] = [
        Devices(device_factory),
        EchoCancellation(echo_settings),
        BufferedAudio(),
        HueActivity(cara_directory / "hue.yaml"),
        Deepgram(stt_model="flux-general-multi", tts_model="aura-2-viktoria-de"),
        SpeechToText(),
        TextToSpeech(),
    ]
    speakers = cara_directory / "speakers"
    if (speakers / DATABASE_FILENAME).is_file():
        speaker_identification = SpeakerIdentification(speakers)
        plugins.append(speaker_identification)

    wake_word_settings = WakeWordSettings(wake_word=WakeWord.HEY_MYCROFT)
    return [
        *plugins,
        SpokenConversation(speech_start_timeout=8.0),
        WakeWordActivation(wake_word_settings),
        InterruptOnSpeech(
            min_level_dbfs=-45.0,
            min_speech_probability=0.6,
            min_speech_seconds=0.35,
            max_echo_confidence=0.5,
        ),
        VoiceTurns(max_echo_confidence=0.5),
    ]


def _session_plugins(cara_directory: Path, thread_store: ThreadStore) -> list[Plugin]:
    return [
        WebSearch(),
        Weather(),
        Clock(),
        LocalWorkspace(root=cara_directory),
        Filesystem(),
        Commands(programs=("hueify", "sonos", "spogo")),
        HueSkills(),
        SonosSkills(),
        SpotifySkills(),
        ThreadHistory(thread_store),
        # Keep the stable prompt prefix cacheable when a workspace file changes.
        Memory(cara_directory),
    ]
