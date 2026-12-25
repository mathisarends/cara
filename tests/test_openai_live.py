import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager

import httpx2
import pytest
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from av import AudioFrame as MediaFrame
from doubles import TextSynthesizer
from harnessed import Agent, Plugin, tool
from harnessed.integrations.openai_live import VoiceAgent
from harnessed.testing import ScriptedModel, call
from openai import AsyncOpenAI, DefaultAsyncHttpxClient
from websockets.asyncio.server import ServerConnection, serve

from cara import LiveThread
from cara.audio import AudioFormat, AudioFrame
from cara.extensions.openai_live.media import MicrophoneTrack
from cara.extensions.openai_live.turns import LiveTurns
from cara.situation import VOICE_ORIGIN
from cara.threads import ThreadStore
from cara.voice import ActivationKind, spoken as backend

_SIGNAL = b"\x00\x18\x00\x18\x00\xe8\x00\xe8" * 640


class _Locate(Plugin):
    @tool(description="Identify the room.", readonly=True)
    def locate(self) -> str:
        origin = VOICE_ORIGIN.get()
        return origin.room_id if origin is not None else "unknown"


@asynccontextmanager
async def _announcements() -> AsyncGenerator[TextSynthesizer]:
    voice = TextSynthesizer()
    voice.output_format = AudioFormat(sample_rate=24_000)
    yield voice


def test_live_audio_delegates_to_the_room_agent_and_reuses_the_call(tmp_path):
    async def run() -> None:
        peer = _LivePeer()
        async with asyncio.timeout(15), AsyncExitStack() as resources:
            openai = await resources.enter_async_context(_live_client(peer))
            locate = _Locate()
            response = call(_Locate.locate)
            model = ScriptedModel([response, "In the kitchen."])
            agent = Agent(model=model, plugins=[locate])
            store = ThreadStore(tmp_path / "live.sqlite3")
            await resources.enter_async_context(store)
            thread = LiveThread(agent, store)
            turns = _live_turns(thread, openai)
            resources.push_async_callback(turns.close)
            events = turns.events()
            audio = turns.output_audio()
            request = backend.StartTurn(ActivationKind.WAKE_WORD, room_id="kitchen")
            turn = await _speak_a_turn(turns, request)
            await _expect(events, backend.ConversationStarted)
            await peer.hear_the_microphone()
            await peer.transcribe("Where am I?", start_ms=0, end_ms=500)
            await _expect(events, backend.InputSpeechStarted)
            await peer.delegate(offset_ms=500)
            await _expect(
                events,
                backend.TranscriptCompleted,
                backend.AssistantToolStarted,
                backend.AssistantToolCompleted,
            )
            assert await peer.commentary.get() == "In the kitchen."
            assert any(
                message.text == "kitchen" for message in model.requests[-1].messages
            )
            peer.speak()
            await _expect(events, backend.AssistantTextStarted)
            assert any(await _spoken_audio(audio, turn))
            await turns.playback_completed(turn)
            await _expect(events, backend.TurnCompleted)
            follow_up = await anext(events)
            assert isinstance(follow_up, backend.TurnStarted)
            await peer.transcribe("Repeat that.", start_ms=2000, end_ms=2200)
            await _expect(events, backend.InputSpeechStarted)
            peer.speak()
            await _expect(
                events, backend.TranscriptCompleted, backend.AssistantTextStarted
            )
            interruption = backend.Interruption(5, 0)
            await turns.interrupt(follow_up.turn, interruption)
            correction = backend.StartTurn(ActivationKind.BARGE_IN, room_id="kitchen")
            replacement = await turns.start_turn(correction)
            await turns.playback_completed(follow_up.turn)
            with pytest.raises(backend.TurnAlreadyActiveError):
                await turns.start_turn(request)
            assert await anext(events) == backend.TurnDiscarded(replacement.turn)
            await _expect(events, backend.ConversationEnded)
            assert thread.thread_id is None
            assert await _saved_messages(store, "room:kitchen") >= 2
            assert await store.latest_thread() is None

    asyncio.run(run())


def test_failed_connection_releases_the_thread_for_the_next_activation():
    def reject(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(403, json={"error": {"message": "Access denied"}})

    async def run() -> None:
        transport = httpx2.MockTransport(reject)
        http_client = DefaultAsyncHttpxClient(transport=transport)
        openai = AsyncOpenAI(api_key="offline", http_client=http_client, max_retries=0)
        model = ScriptedModel([])
        agent = Agent(model=model)
        thread = LiveThread(agent)
        turns = _live_turns(thread, openai)
        async with asyncio.timeout(10), openai, AsyncExitStack() as resources:
            resources.push_async_callback(turns.close)
            events = turns.events()
            request = backend.StartTurn(ActivationKind.WAKE_WORD)
            first = await turns.start_turn(request)
            assert isinstance(await anext(events), backend.ConversationStarted)
            failure = await anext(events)
            assert isinstance(failure, backend.TurnFailed)
            assert failure.turn == first.turn
            assert isinstance(await anext(events), backend.ConversationEnded)
            assert thread.thread_id is None
            second = await turns.start_turn(request)
            assert second.turn != first.turn
            await turns.close()
            assert isinstance(await anext(events), backend.ConversationStarted)
            assert isinstance(await anext(events), backend.ConversationEnded)
            assert isinstance(await anext(events), backend.SessionClosed)

    asyncio.run(run())


def test_verbatim_announcements_need_no_live_connection():
    async def run() -> None:
        model = ScriptedModel([])
        agent = Agent(model=model)
        voice = VoiceAgent(agent)
        turns = LiveTurns(
            voice, speech_start_timeout_seconds=3, announcement_voice=_announcements
        )
        async with asyncio.timeout(5), AsyncExitStack() as resources:
            resources.push_async_callback(turns.close)
            events = turns.events()
            audio = turns.output_audio()
            started = await turns.start_assistant_turn(
                "Dinner!", follow_up=False, verbatim=True
            )
            assert isinstance(await anext(events), backend.ConversationStarted)
            assert isinstance(await anext(events), backend.AssistantTextStarted)
            frame = await anext(audio)
            assert isinstance(frame, backend.BackendAudioFrame)
            assert frame.pcm == b"Dinner!"
            assert isinstance(await anext(audio), backend.BackendAudioEnd)
            await turns.playback_completed(started.turn)
            assert isinstance(await anext(events), backend.TurnCompleted)
            assert isinstance(await anext(events), backend.ConversationEnded)
            assert not model.requests

    asyncio.run(run())


def _live_turns(thread: LiveThread, client: AsyncOpenAI) -> LiveTurns:
    voice = VoiceAgent(thread, client=client)
    return LiveTurns(
        voice, speech_start_timeout_seconds=3, announcement_voice=_announcements
    )


async def _speak_a_turn(
    turns: LiveTurns, request: backend.StartTurn
) -> backend.TurnRef:
    started = await turns.start_turn(request)
    microphone = AudioFrame(0, _SIGNAL)
    await turns.send_input(started.turn, microphone)
    await turns.end_input(started.turn, 1)
    return started.turn


async def _saved_messages(store: ThreadStore, scope: str) -> int:
    saved = await store.latest_thread(scope=scope)
    return 0 if saved is None else saved.message_count


async def _expect(
    events: AsyncIterator[backend.BackendEvent], *kinds: type[backend.BackendEvent]
) -> None:
    for kind in kinds:
        assert isinstance(await anext(events), kind)


async def _spoken_audio(
    audio: AsyncIterator[backend.BackendAudio], turn: backend.TurnRef
) -> bytes:
    received = bytearray()
    async for item in audio:
        assert item.turn == turn
        if isinstance(item, backend.BackendAudioEnd):
            break
        received.extend(item.pcm)
    return bytes(received)


class _LivePeer:
    def __init__(self) -> None:
        configuration = RTCConfiguration(iceServers=[])
        self._connection = RTCPeerConnection(configuration)
        self._voice = MicrophoneTrack()
        self._connection.addTrack(self._voice)
        self._socket: asyncio.Future[ServerConnection] = (
            asyncio.get_running_loop().create_future()
        )
        self.commentary: asyncio.Queue[str] = asyncio.Queue()

    async def close(self) -> None:
        await self._connection.close()

    async def negotiate(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        offer = RTCSessionDescription(sdp=body["transport"]["sdp"], type="offer")
        await self._connection.setRemoteDescription(offer)
        answer = await self._connection.createAnswer()
        await self._connection.setLocalDescription(answer)
        description = self._connection.localDescription
        assert description is not None
        return httpx2.Response(
            200,
            json={
                "session": {"id": "test-call"},
                "transport": {"type": "webrtc", "sdp": description.sdp},
            },
        )

    async def sideband(self, socket: ServerConnection) -> None:
        self._socket.set_result(socket)
        async for data in socket:
            command = json.loads(data)
            if command["type"] == "session.commentary.append":
                self.commentary.put_nowait(command["content"])
            if command["type"] == "session.close":
                await self._send(
                    {
                        "type": "session.closed",
                        "event_id": "closed",
                        "reason": "close_requested",
                        "usage": {"seconds": 2},
                        "session": {},
                    }
                )
                return

    async def hear_the_microphone(self) -> None:
        await self._socket
        remote = self._connection.getReceivers()[0].track
        assert remote is not None
        while True:
            frame = await remote.recv()
            if isinstance(frame, MediaFrame) and frame.to_ndarray().max() > 200:
                return

    def speak(self) -> None:
        self._voice.append(_SIGNAL)

    async def transcribe(self, text: str, *, start_ms: int, end_ms: int) -> None:
        await self._send(
            {
                "type": "session.input_transcript.delta",
                "event_id": f"heard-{start_ms}",
                "start_ms": start_ms,
                "end_ms": end_ms,
                "delta": text,
            }
        )

    async def delegate(self, *, offset_ms: int) -> None:
        await self._send(
            {
                "type": "session.delegation.created",
                "event_id": "work",
                "offset_ms": offset_ms,
                "delegation": {"id": "job", "type": "delegation", "target": "client"},
            }
        )

    async def _send(self, event: Mapping[str, object]) -> None:
        socket = await self._socket
        await socket.send(json.dumps(event))


@asynccontextmanager
async def _live_client(peer: _LivePeer) -> AsyncGenerator[AsyncOpenAI]:
    transport = httpx2.MockTransport(peer.negotiate)
    http_client = DefaultAsyncHttpxClient(transport=transport)
    async with serve(peer.sideband, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        openai = AsyncOpenAI(
            api_key="offline",
            websocket_base_url=f"ws://127.0.0.1:{port}/v1",
            http_client=http_client,
            max_retries=0,
        )
        async with openai:
            try:
                yield openai
            finally:
                await peer.close()
