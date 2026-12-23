from collections.abc import AsyncGenerator, AsyncIterator, Sequence

from vocalbin import LiveAudio, events
from vocalbin.openai import SemanticVad, Transcriber

from cara.speech import (
    FinalTranscript,
    RecognitionEvent,
    SpeechDetected,
    starting_with,
)

from .settings import OpenAITranscriptionSettings

_REPLY_CONTEXT_CHARACTERS = 400


class RealtimeRecognition:
    def __init__(
        self,
        transcription_settings: OpenAITranscriptionSettings,
        *,
        transcriber: Transcriber,
        sample_rate: int,
        keyterms: Sequence[str],
    ) -> None:
        self._keyterms = tuple(keyterms)
        self._sample_rate = sample_rate
        turn_detection = SemanticVad(eagerness=transcription_settings.eagerness)
        self._transcriber = transcriber.with_options(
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
        first_chunk = await anext(audio, None)
        if first_chunk is None:
            return
        chunks = starting_with(first_chunk, audio)
        live_audio = LiveAudio(chunks, sample_rate=self._sample_rate)
        terms = tuple(dict.fromkeys((*self._keyterms, *keyterms)))
        prompt = _prompt(terms, previous_reply)
        transcriber = self._transcriber.with_options(prompt=prompt)
        async with transcriber.listen(live_audio) as turns:
            async for event in turns:
                match event:
                    case events.TurnStart():
                        yield SpeechDetected()
                    case events.TurnEnd(transcript=transcript):
                        yield FinalTranscript(transcript)
                        return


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
    _, _, words = end.partition(" ")
    return words or end
