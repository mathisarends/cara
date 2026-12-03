from harnessed import Plugin

from cara.audio import BufferedAudio, Devices, OutputSwitching, SwitchableOutputDevices
from cara.extensions.acknowledgements import SpokenAcknowledgements
from cara.extensions.barge_in import InterruptOnSpeech, InterruptOnWakeWord
from cara.extensions.deepgram import Deepgram
from cara.extensions.earcons import Earcons
from cara.extensions.echo_cancellation import EchoCancellation, EchoCancellationSettings
from cara.extensions.hue import HueActivity
from cara.extensions.local_audio import LocalMicrophone
from cara.extensions.speakers import DATABASE_FILENAME, SpeakerIdentification
from cara.extensions.wake_word import WakeWordActivation
from cara.settings import BargeInStrategy
from cara.speech import SpeechToText, TextToSpeech
from cara.voice import RoomAnnouncements, SpokenConversation, VoiceTurns

from .contribution import Contribution
from .core import Core


def voice(core: Core) -> Contribution:
    """Hear and answer the user through the configured microphones and speakers."""
    settings = core.settings
    turn_taking = settings.turn_taking
    microphone_factories = {
        name: LocalMicrophone(index) for name, index in settings.audio.inputs.items()
    }
    device_factory = SwitchableOutputDevices(
        microphone_factories, core.switchable_output
    )
    echo_settings = EchoCancellationSettings()
    deepgram = Deepgram(
        stt_model=settings.deepgram.stt_model,
        tts_model=settings.deepgram.tts_model,
        eot_threshold=turn_taking.end_confidence,
        eager_eot_threshold=turn_taking.likely_end_threshold,
    )
    runtime: list[Plugin] = [
        Devices(device_factory),
        EchoCancellation(echo_settings),
        BufferedAudio(),
        Earcons(),
        HueActivity(core.paths.hue),
        deepgram,
        SpeechToText(),
        TextToSpeech(),
        _acknowledgements(core),
        *_speaker_identification(core),
        SpokenConversation(
            turn_taking.speech_start_timeout_seconds,
            early_response=turn_taking.early_response,
        ),
        WakeWordActivation(settings.wake_word),
        _barge_in(settings.audio.barge_in),
        VoiceTurns(room_routing=core.room_routing),
    ]
    output_switching = OutputSwitching(
        core.switchable_output, room_routing_enabled=core.room_routing is not None
    )
    conversation: list[Plugin] = [output_switching]
    if core.room_routing is not None:
        announcements = RoomAnnouncements(core.room_routing, core.proactive_prompts)
        conversation.append(announcements)
    return Contribution(runtime=tuple(runtime), conversation=tuple(conversation))


def _acknowledgements(core: Core) -> SpokenAcknowledgements:
    language = core.settings.language
    acknowledgement_model = core.settings.llms.acknowledgements
    if acknowledgement_model is None:
        return SpokenAcknowledgements(
            core.switchable_model, language=language, steering_only=True
        )
    model = core.switchable_model.model_for(acknowledgement_model)
    return SpokenAcknowledgements(model, language=language)


def _speaker_identification(core: Core) -> list[Plugin]:
    # Recognizing who speaks needs speakers enrolled with the speakers CLI.
    speakers = core.paths.speakers
    if not (speakers / DATABASE_FILENAME).is_file():
        return []
    speaker_identification = SpeakerIdentification(speakers)
    return [speaker_identification]


def _barge_in(strategy: BargeInStrategy) -> Plugin:
    match strategy:
        case "speech":
            return InterruptOnSpeech()
        case "wake_word":
            return InterruptOnWakeWord()
