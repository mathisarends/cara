from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

from harnessed import Plugin
from harnessed.kernel import Scope

from cara.extensions.acknowledgements import SpokenAcknowledgements
from cara.extensions.deepgram import Deepgram
from cara.extensions.openai_transcription import OpenAITranscription
from cara.extensions.speakers import DATABASE_FILENAME, SpeakerIdentification
from cara.extensions.voice_recordings import VoiceRecordings
from cara.extras import Extra, require_extra
from cara.llms import SwitchableModel
from cara.settings import CaraSettings
from cara.situation import VoiceOrigin
from cara.speech import SPEECH_SYNTHESIS, SpeechSynthesis, SpeechToText, TextToSpeech
from cara.voice import SpokenConversation

from .conversations import ConversationWorkspace
from .devices import DeviceRouting
from .fast_path import command_plugins


def voice_plugins(
    settings: CaraSettings,
    workspace: ConversationWorkspace,
    devices: DeviceRouting,
    *,
    on_speech: Callable[[VoiceOrigin], None] | None,
) -> Iterator[Plugin | None]:
    turn_taking = settings.turn_taking
    if settings.openai_live is not None:
        require_extra(Extra.OPENAI_LIVE, "openai_live")
        from cara.extensions.openai_live import OpenAILive

        video_source = None
        if settings.openai_live.video:
            require_extra(Extra.CAMERA, "openai_live.video")
            camera = workspace.camera_recording
            if camera is None:
                raise RuntimeError("Live video needs a camera")
            video_source = camera.live_frames
        announcements = partial(_announcement_voice, settings)
        yield OpenAILive(
            settings.openai_live,
            language=settings.language,
            speech_start_timeout_seconds=turn_taking.speech_start_timeout_seconds,
            announcement_voice=announcements,
            video_source=video_source,
            on_speech=on_speech,
        )
        return

    yield _deepgram(settings)
    yield _speech_recognition(settings)
    yield from command_plugins(
        workspace.root, settings, devices.output, beat_sync=workspace.beat_sync
    )
    yield TextToSpeech(voice_effect=settings.voice_effect)
    yield acknowledgements(settings, workspace.model)
    yield _speaker_identification(workspace.root / "speakers")
    yield _voice_recordings(settings)
    yield SpokenConversation(
        turn_taking.speech_start_timeout_seconds,
        early_response=turn_taking.early_response,
        command_rules=devices.command_rules,
        on_speech=on_speech,
    )


def acknowledgements(
    settings: CaraSettings, switchable_model: SwitchableModel
) -> Plugin:
    language = settings.language
    acknowledgements = settings.acknowledgements
    if acknowledgements is None:
        return SpokenAcknowledgements(
            switchable_model, language=language, steering_only=True
        )
    model = switchable_model.model_for(acknowledgements.model)
    return SpokenAcknowledgements(
        model, language=language, service_tier=acknowledgements.service_tier
    )


def _deepgram(settings: CaraSettings) -> Deepgram:
    deepgram = settings.deepgram
    turn_taking = settings.turn_taking
    stt_model = deepgram.stt_model if settings.openai_transcription is None else None
    return Deepgram(
        stt_model=stt_model,
        tts_model=deepgram.tts_model,
        language_hints=deepgram.stt_languages,
        keyterms=deepgram.stt_keyterms,
        eot_threshold=turn_taking.end_confidence,
        eager_eot_threshold=turn_taking.likely_end_threshold,
    )


def _speech_recognition(settings: CaraSettings) -> Plugin:
    transcription = settings.openai_transcription
    if transcription is None:
        return SpeechToText()
    return OpenAITranscription(transcription, keyterms=settings.deepgram.stt_keyterms)


def _speaker_identification(speakers: Path) -> SpeakerIdentification | None:
    if not (speakers / DATABASE_FILENAME).is_file():
        return None
    require_extra(Extra.SPEAKERS, "speaker identification")
    return SpeakerIdentification(speakers)


def _voice_recordings(settings: CaraSettings) -> VoiceRecordings | None:
    if settings.voice_recordings.endpoint is None:
        return None
    require_extra(Extra.RECORDINGS, "voice recordings")
    return VoiceRecordings(settings.voice_recordings)


@asynccontextmanager
async def _announcement_voice(
    settings: CaraSettings,
) -> AsyncGenerator[SpeechSynthesis]:
    deepgram = Deepgram(tts_model=settings.deepgram.tts_model)
    synthesis = TextToSpeech(voice_effect=settings.voice_effect)
    async with Scope() as scope:
        await scope.install([deepgram, synthesis], strict=True, settle=True)
        yield scope[SPEECH_SYNTHESIS]
