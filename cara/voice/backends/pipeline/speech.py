from harnessed import Plugin

from cara.speech import SpeechToText, TextToSpeech, VoiceEffect
from cara.speech.deepgram import Deepgram, DeepgramSettings
from cara.speech.openai_transcription import (
    OpenAITranscription,
    OpenAITranscriptionSettings,
)
from cara.voice import TurnTakingSettings


def speech_plugins(
    deepgram: DeepgramSettings,
    turn_taking: TurnTakingSettings,
    *,
    transcription: OpenAITranscriptionSettings | None,
    voice_effect: VoiceEffect | None,
) -> tuple[Plugin, ...]:
    synthesis = TextToSpeech(voice_effect=voice_effect)
    if transcription is not None:
        voice = Deepgram(tts_model=deepgram.tts_model)
        recognition = OpenAITranscription(transcription, keyterms=deepgram.stt_keyterms)
        return voice, recognition, synthesis

    provider = Deepgram(
        stt_model=deepgram.stt_model,
        tts_model=deepgram.tts_model,
        language_hints=deepgram.stt_languages,
        keyterms=deepgram.stt_keyterms,
        eot_threshold=turn_taking.end_confidence,
        eager_eot_threshold=turn_taking.likely_end_threshold,
    )
    return provider, SpeechToText(), synthesis
