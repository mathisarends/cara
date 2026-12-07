import io
import wave
from collections.abc import Sequence

from vocalbin.openai import SpeechToText

from cara.audio import AudioFormat

# The end of Cara's reply that goes into the prompt; it usually holds the
# question the user answers.
_REPLY_CONTEXT_CHARACTERS = 400


class OpenAITurnTranscriber:
    """Writes a finished turn down with an OpenAI transcription model.

    The prompt tells the model where the speech comes from, which names to
    expect and what Cara said just before.
    """

    def __init__(self, speech_to_text: SpeechToText, keyterms: Sequence[str]) -> None:
        self._speech_to_text = speech_to_text
        self._keyterms = tuple(keyterms)

    async def transcribe(
        self, pcm: bytes, audio_format: AudioFormat, *, previous_reply: str | None
    ) -> str:
        recording = _wav(pcm, audio_format)
        prompt = _prompt(self._keyterms, previous_reply)
        transcript = await self._speech_to_text.transcribe(recording, prompt=prompt)
        return transcript.text


def _wav(pcm: bytes, audio_format: AudioFormat) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as recording:
        recording.setnchannels(audio_format.channels)
        recording.setsampwidth(audio_format.sample_width)
        recording.setframerate(audio_format.sample_rate)
        recording.writeframes(pcm)
    return buffer.getvalue()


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
