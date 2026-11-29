from harnessed.kernel import PluginBase

from cara.config import (
    AudioOutputType,
    BargeInType,
    CaraConfig,
    SpeechBargeInConfig,
)
from cara.echo_cancellation import EchoCancellationSettings
from cara.plugins.audio import BufferedAudio, Devices, LocalDevices, SonosDevices
from cara.plugins.deepgram import DeepgramRecognition, DeepgramSynthesis
from cara.plugins.earcons import Earcons
from cara.plugins.voice import (
    InterruptOnSpeech,
    InterruptOnWakeWord,
    SpokenConversation,
    VoiceTurns,
    WakeWordActivation,
)
from cara.sonos import SonosSettings
from cara.wakeword import WakeWord, WakeWordSettings


def voice_plugins(settings: CaraConfig) -> list[PluginBase]:
    if settings.audio.output.type is AudioOutputType.SONOS:
        assert settings.sonos is not None  # Validated by CaraConfig.
        sonos = SonosSettings(
            ip_address=settings.sonos.ip_address,
            local_host=settings.sonos.local_host,
            clip_volume_boost=settings.sonos.clip_volume_boost,
            clip_prebuffer_seconds=settings.sonos.clip_prebuffer_seconds,
        )
        devices = SonosDevices(sonos)
    else:
        devices = LocalDevices()

    echo = settings.audio.echo_cancellation
    cancellation = None
    if echo.enabled:
        cancellation = EchoCancellationSettings(
            sample_rate=echo.sample_rate,
            reference_history_seconds=echo.reference_history_seconds,
            max_upload_echo_confidence=echo.max_upload_echo_confidence,
        )
    plugins: list[PluginBase] = [
        Devices(devices),
        BufferedAudio(cancellation),
        DeepgramRecognition(settings.deepgram.stt_model),
        DeepgramSynthesis(settings.deepgram.tts_model),
        SpokenConversation(settings.session.speech_start_timeout),
    ]
    wake = settings.activation.wake_word
    if wake.enabled:
        word = WakeWord(f"{wake.word.value}_v0.1")
        detector = WakeWordSettings(
            wake_word=word,
            sensitivity=wake.sensitivity,
            cooldown=wake.cooldown_seconds,
            strip_from_command=wake.strip_from_command,
        )
        wake_word = WakeWordActivation(detector)
        plugins.append(wake_word)
    if isinstance(settings.barge_in, SpeechBargeInConfig):
        interrupt_on_speech = InterruptOnSpeech(settings.barge_in)
        plugins.append(interrupt_on_speech)
    elif settings.barge_in.type is BargeInType.WAKE_WORD:
        interrupt_on_wake_word = InterruptOnWakeWord()
        plugins.append(interrupt_on_wake_word)
    if settings.integrations.sounds.enabled:
        earcons = Earcons()
        plugins.append(earcons)
    voice_turns = VoiceTurns(max_echo_confidence=echo.max_upload_echo_confidence)
    plugins.append(voice_turns)
    return plugins
