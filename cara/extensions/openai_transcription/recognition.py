import asyncio
import base64
import json
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from contextlib import aclosing
from typing import Any

from websockets.asyncio.client import ClientConnection, connect

from cara.speech import FinalTranscript, RecognitionEvent, SpeechDetected

from .resampling import PcmResampler
from .settings import TurnEagerness

_REALTIME_URL = "wss://api.openai.com/v1/realtime?intent=transcription"
# The only PCM rate the Realtime API takes.
_REALTIME_SAMPLE_RATE = 24_000
# The end of Cara's reply that goes into the prompt; it usually holds the
# question the user answers.
_REPLY_CONTEXT_CHARACTERS = 400
# OpenAI committed the turn just before Cara did, so there was nothing left.
_EMPTY_COMMIT = "input_audio_buffer_commit_empty"


class RealtimeRecognition:
    """Follows each turn of the user in an OpenAI Realtime transcription session.

    OpenAI hears when the user has finished and writes the turn down in the
    same session. The prompt tells the model where the speech comes from,
    which names to expect and what Cara said just before.
    """

    def __init__(
        self,
        *,
        api_key: str,
        sample_rate: int,
        model: str,
        language: str | None,
        eagerness: TurnEagerness,
        keyterms: Sequence[str],
        url: str = _REALTIME_URL,
    ) -> None:
        self._api_key = api_key
        self._sample_rate = sample_rate
        self._model = model
        self._language = language
        self._eagerness = eagerness
        self._keyterms = tuple(keyterms)
        self._url = url

    async def recognize(
        self, audio: AsyncIterator[bytes], *, previous_reply: str | None = None
    ) -> AsyncGenerator[RecognitionEvent]:
        session_update = self._session_update(previous_reply)
        headers = {"Authorization": f"Bearer {self._api_key}"}
        async with connect(
            self._url, additional_headers=headers, max_size=None
        ) as connection:
            await connection.send(session_update)
            resampler = PcmResampler(self._sample_rate, _REALTIME_SAMPLE_RATE)
            turn = _RealtimeTurn(connection, resampler)
            sending = asyncio.create_task(turn.send(audio))
            try:
                async with aclosing(turn.events()) as turn_events:
                    async for event in turn_events:
                        yield event
                        if isinstance(event, FinalTranscript):
                            return
                # The session closed before the turn ended, because the audio
                # ended without speech or failed; a failure is raised here.
                await sending
            finally:
                sending.cancel()
                await asyncio.wait((sending,))
                if not sending.cancelled():
                    # Once the turn is over, how the audio ended no longer
                    # matters; reading it keeps asyncio from reporting it.
                    sending.exception()

    def _session_update(self, previous_reply: str | None) -> str:
        transcription: dict[str, str] = {
            "model": self._model,
            "prompt": _prompt(self._keyterms, previous_reply),
        }
        if self._language is not None:
            transcription["language"] = self._language
        audio_input = {
            "format": {"type": "audio/pcm", "rate": _REALTIME_SAMPLE_RATE},
            "transcription": transcription,
            "turn_detection": {"type": "semantic_vad", "eagerness": self._eagerness},
        }
        session = {"type": "transcription", "audio": {"input": audio_input}}
        return json.dumps({"type": "session.update", "session": session})


class _RealtimeTurn:
    """One turn in a Realtime session: the audio going out, the events coming in."""

    def __init__(self, connection: ClientConnection, resampler: PcmResampler) -> None:
        self._connection = connection
        self._resampler = resampler
        self._speech_started = False
        # The first audio OpenAI committed, which holds the turn.
        self._item_id: str | None = None

    async def send(self, audio: AsyncIterator[bytes]) -> None:
        try:
            async for chunk in audio:
                pcm = self._resampler.convert(chunk)
                if pcm:
                    await self._connection.send(_append(pcm))
            if not self._speech_started:
                # Without speech there is no turn to wait for.
                await self._connection.close()
            elif self._item_id is None:
                # The audio ended before OpenAI heard the end of the turn.
                await self._connection.send(
                    json.dumps({"type": "input_audio_buffer.commit"})
                )
        except Exception:
            # Closing wakes the events, which then report this failure.
            await self._connection.close()
            raise

    async def events(self) -> AsyncGenerator[RecognitionEvent]:
        async for message in self._connection:
            event: dict[str, Any] = json.loads(message)
            match event["type"]:
                case "input_audio_buffer.speech_started":
                    self._speech_started = True
                    yield SpeechDetected()
                case "input_audio_buffer.committed" if self._item_id is None:
                    self._item_id = event["item_id"]
                case "conversation.item.input_audio_transcription.completed" if (
                    event["item_id"] == self._item_id
                ):
                    yield FinalTranscript(event["transcript"].strip())
                    return
                case "conversation.item.input_audio_transcription.failed" if (
                    event["item_id"] == self._item_id
                ):
                    reason = event["error"]["message"]
                    raise RuntimeError(
                        f"OpenAI could not transcribe the turn: {reason}"
                    )
                case "error" if event["error"].get("code") != _EMPTY_COMMIT:
                    reason = event["error"]["message"]
                    raise RuntimeError(f"OpenAI transcription failed: {reason}")


def _append(pcm: bytes) -> str:
    audio = base64.b64encode(pcm).decode("ascii")
    return json.dumps({"type": "input_audio_buffer.append", "audio": audio})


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
