import asyncio
import base64
import json
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve

from cara.extensions.openai_transcription import RealtimeRecognition
from cara.speech import FinalTranscript, RecognitionEvent, SpeechDetected

# One second of 16 kHz microphone audio in 20 ms chunks.
_CHUNK = bytes(320 * 2)
_CHUNKS = 50


class _OpenAISession:
    """OpenAI's side of one Realtime transcription session."""

    def __init__(self, connection: ServerConnection) -> None:
        self._connection = connection
        self.session_update: dict[str, Any] = {}
        self.audio = bytearray()

    async def receive(self) -> dict[str, Any]:
        message = json.loads(await self._connection.recv())
        match message["type"]:
            case "session.update":
                self.session_update = message
            case "input_audio_buffer.append":
                self.audio.extend(base64.b64decode(message["audio"]))
        return message

    async def receive_until(self, message_type: str) -> None:
        while (await self.receive())["type"] != message_type:
            pass

    async def receive_audio(self, size: int) -> None:
        while len(self.audio) < size:
            await self.receive()

    async def send(self, event_type: str, **fields: Any) -> None:
        await self._connection.send(json.dumps({"type": event_type, **fields}))

    async def hear_turn(self, transcript: str) -> None:
        await self.send("input_audio_buffer.speech_started", item_id="item_1")
        await self.send("input_audio_buffer.committed", item_id="item_1")
        await self.send(
            "conversation.item.input_audio_transcription.completed",
            item_id="item_1",
            transcript=transcript,
        )

    async def drain(self) -> None:
        async for _ in self._connection:
            pass


type _Script = Callable[[_OpenAISession], Awaitable[None]]


class _FakeOpenAI:
    """A local stand-in for OpenAI's Realtime endpoint, playing ``script``."""

    def __init__(self, url: str, sessions: list[_OpenAISession]) -> None:
        self.url = url
        self.sessions = sessions


@asynccontextmanager
async def _server(script: _Script) -> AsyncGenerator[_FakeOpenAI]:
    sessions: list[_OpenAISession] = []

    async def handle(connection: ServerConnection) -> None:
        session = _OpenAISession(connection)
        sessions.append(session)
        await script(session)

    async with serve(handle, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        yield _FakeOpenAI(f"ws://127.0.0.1:{port}", sessions)


def _recognition(openai: _FakeOpenAI) -> RealtimeRecognition:
    return RealtimeRecognition(
        api_key="test-key",
        sample_rate=16_000,
        model="gpt-transcribe",
        language="de",
        eagerness="high",
        keyterms=("Sonos",),
        url=openai.url,
    )


async def _microphone(ended: asyncio.Event | None = None) -> AsyncIterator[bytes]:
    """Hands over one second of audio, then waits like a quiet microphone."""
    for _ in range(_CHUNKS):
        yield _CHUNK
    await (ended or asyncio.Event()).wait()


async def _recognize(
    recognition: RealtimeRecognition,
    audio: AsyncIterator[bytes],
    *,
    previous_reply: str | None = None,
    on_speech: Callable[[], None] = lambda: None,
) -> list[RecognitionEvent]:
    recognized: list[RecognitionEvent] = []
    stream = recognition.recognize(audio, previous_reply=previous_reply)
    async with asyncio.timeout(5), aclosing(stream):
        async for event in stream:
            recognized.append(event)
            if isinstance(event, SpeechDetected):
                on_speech()
    return recognized


def test_the_users_turn_ends_with_what_openai_wrote_down() -> None:
    async def script(session: _OpenAISession) -> None:
        await session.receive_until("input_audio_buffer.append")
        await session.hear_turn(" Mach das Licht im Arbeitszimmer an. ")
        await session.drain()

    async def run() -> list[RecognitionEvent]:
        async with _server(script) as openai:
            return await _recognize(_recognition(openai), _microphone())

    recognized = asyncio.run(run())

    assert recognized == [
        SpeechDetected(),
        FinalTranscript("Mach das Licht im Arbeitszimmer an."),
    ]


def test_openai_hears_the_microphone_at_24_khz() -> None:
    async def script(session: _OpenAISession) -> None:
        # One second at 24 kHz, two bytes per sample.
        await session.receive_audio(48_000)
        await session.hear_turn("Hallo")
        await session.drain()

    async def run() -> _OpenAISession:
        async with _server(script) as openai:
            await _recognize(_recognition(openai), _microphone())
            return openai.sessions[0]

    session = asyncio.run(run())

    assert len(session.audio) == 48_000


def test_openai_is_told_what_cara_just_asked() -> None:
    async def script(session: _OpenAISession) -> None:
        await session.receive_until("input_audio_buffer.append")
        await session.hear_turn("Queen")
        await session.drain()

    async def run() -> _OpenAISession:
        async with _server(script) as openai:
            recognition = _recognition(openai)
            await _recognize(
                recognition, _microphone(), previous_reply="Welchen Künstler?"
            )
            return openai.sessions[0]

    session = asyncio.run(run())

    audio_input = session.session_update["session"]["audio"]["input"]
    assert audio_input["transcription"] == {
        "model": "gpt-transcribe",
        "language": "de",
        "prompt": (
            "Spoken requests to Cara, a voice assistant at home. Terms: Sonos. "
            'Cara just said: "Welchen Künstler?"'
        ),
    }


def test_a_turn_cut_off_by_the_end_of_the_audio_is_still_written_down() -> None:
    async def script(session: _OpenAISession) -> None:
        await session.receive_until("input_audio_buffer.append")
        await session.send("input_audio_buffer.speech_started", item_id="item_1")
        await session.receive_until("input_audio_buffer.commit")
        await session.send("input_audio_buffer.committed", item_id="item_1")
        await session.send(
            "conversation.item.input_audio_transcription.completed",
            item_id="item_1",
            transcript="Spiel Musik",
        )
        await session.drain()

    async def run() -> list[RecognitionEvent]:
        audio_ended = asyncio.Event()
        async with _server(script) as openai:
            return await _recognize(
                _recognition(openai),
                _microphone(audio_ended),
                on_speech=audio_ended.set,
            )

    recognized = asyncio.run(run())

    assert recognized == [SpeechDetected(), FinalTranscript("Spiel Musik")]


def test_audio_that_ends_without_speech_ends_the_recognition() -> None:
    async def script(session: _OpenAISession) -> None:
        await session.drain()

    async def run() -> list[RecognitionEvent]:
        audio_ended = asyncio.Event()
        audio_ended.set()
        async with _server(script) as openai:
            return await _recognize(_recognition(openai), _microphone(audio_ended))

    recognized = asyncio.run(run())

    assert recognized == []


def test_an_openai_error_fails_the_turn() -> None:
    async def script(session: _OpenAISession) -> None:
        await session.receive_until("session.update")
        error = {"type": "invalid_request_error", "message": "Unknown model"}
        await session.send("error", error=error)
        await session.drain()

    async def run() -> None:
        async with _server(script) as openai:
            await _recognize(_recognition(openai), _microphone())

    with pytest.raises(RuntimeError, match="Unknown model"):
        asyncio.run(run())
