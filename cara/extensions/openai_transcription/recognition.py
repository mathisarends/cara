from collections.abc import AsyncGenerator, AsyncIterator, Sequence

from vocalbin import events
from vocalbin.openai import StreamingSpeechToText
from vocalbin.openai.realtime import Provider, SemanticVadConfig

from cara.speech import FinalTranscript, RecognitionEvent, SpeechDetected

from .settings import OpenAITranscriptionSettings

# The end of Cara's reply that goes into the prompt; it usually holds the
# question the user answers.
_REPLY_CONTEXT_CHARACTERS = 400


class RealtimeRecognition:
    """Provide Cara's conversation context to one Vocalbin transcription turn."""

    def __init__(
        self,
        transcription_settings: OpenAITranscriptionSettings,
        *,
        realtime_provider: Provider,
        sample_rate: int,
        keyterms: Sequence[str],
    ) -> None:
        self._keyterms = tuple(keyterms)
        turn_detection = SemanticVadConfig(eagerness=transcription_settings.eagerness)
        self._openai_stt = StreamingSpeechToText(
            sample_rate=sample_rate,
            provider=realtime_provider,
            model=transcription_settings.model,
            language=transcription_settings.language,
            turn_detection=turn_detection,
            noise_reduction=None,
        )

    async def recognize(
        self,
        audio: AsyncIterator[bytes],
        *,
        previous_reply: str | None = None,
        keyterms: tuple[str, ...] = (),
    ) -> AsyncGenerator[RecognitionEvent]:
        terms = tuple(dict.fromkeys((*self._keyterms, *keyterms)))
        prompt = _prompt(terms, previous_reply)
        async with self._openai_stt.listen(audio, prompt=prompt) as turns:
            async for event in turns:
                match event:
                    case events.TurnStart():
                        yield SpeechDetected()
                    case events.TurnEnd(transcript=transcript):
                        yield FinalTranscript(transcript)


def _prompt(keyterms: Sequence[str], previous_reply: str | None) -> str:
    parts = ["Spoken requests to Cara, a voice assistant at home."]
    if keyterms:
        parts.append(f"Terms: {', '.join(keyterms)}.")
    if previous_reply is not None and previous_reply.strip():
        parts.append(f'Cara just said: "{_reply_end(previous_reply.strip())}"')
    return " ".join(parts)


def _reply_end(reply: str) -> str:
    if len(reply) <= _REPLY_CONTEXT_CHARACTERS:
        return reply
    end = reply[-_REPLY_CONTEXT_CHARACTERS:]
    # Start at a word, not in the middle of one.
    _, _, words = end.partition(" ")
    return words or end
