from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

from harnessed import Plugin
from harnessed.kernel import Scope

from cara.devices import LiveCameras
from cara.extras import Extra, require_extra
from cara.llms import SwitchableModel
from cara.settings import CaraSettings
from cara.situation import VoiceOrigin
from cara.speech import SPEECH_SYNTHESIS, SpeechSynthesis, TextToSpeech
from cara.speech.deepgram import Deepgram
from cara.speech.speaker_identification import DATABASE_FILENAME, SpeakerIdentification
from cara.voice.acknowledgements import SpokenAcknowledgements
from cara.voice.backends.pipeline import SpokenConversation, speech_plugins
from cara.voice.recordings import VoiceRecordings

from .workspace import ConversationWorkspace


def voice_plugins(
    settings: CaraSettings,
    workspace: ConversationWorkspace,
    cameras: LiveCameras,
    *,
    on_speech: Callable[[VoiceOrigin], None] | None,
) -> Iterator[Plugin | None]:
    turn_taking = settings.turn_taking
    if settings.openai_live is not None:
        require_extra(Extra.OPENAI_LIVE, "openai_live")
        from cara.voice.backends.openai_live import OpenAILive

        announcements = partial(_announcement_voice, settings)
        yield OpenAILive(
            settings.openai_live,
            language=settings.language,
            speech_start_timeout_seconds=turn_taking.speech_start_timeout_seconds,
            announcement_voice=announcements,
            cameras=cameras,
            on_speech=on_speech,
        )
        return

    yield from speech_plugins(
        settings.deepgram,
        turn_taking,
        transcription=settings.openai_transcription,
        voice_effect=settings.voice_effect,
    )
    yield acknowledgements(settings, workspace.model)
    yield _speaker_identification(workspace.root / "speakers")
    yield _voice_recordings(settings)
    yield SpokenConversation(
        turn_taking.speech_start_timeout_seconds,
        early_response=turn_taking.early_response,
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
