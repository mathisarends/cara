import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager

import httpx2
import pytest
from doubles import TextSynthesizer
from harnessed import Agent, Plugin, tool
from harnessed.integrations.openai_live import VoiceAgent
from harnessed.testing import ScriptedModel, call
from openai import AsyncOpenAI, DefaultAsyncHttpxClient
from websockets.asyncio.server import ServerConnection, serve

from cara import LiveThread
from cara.audio import AudioFormat, AudioFrame
from cara.situation import VOICE_ORIGIN
from cara.threads import ThreadStore
from cara.voice import ActivationKind
from cara.voice import spoken as backend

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
    pytest.importorskip("aiortc", reason="Requires the openai-live extra")
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
    from av import AudioFrame as MediaFrame

    from cara.extensions.openai_live.media import MicrophoneTrack
    from cara.extensions.openai_live.turns import LiveTurns

    async def run() -> None:
        configuration = RTCConfiguration(iceServers=[])
        peer = RTCPeerConnection(configuration)
        reply = MicrophoneTrack()
        peer.addTrack(reply)
        connection: asyncio.Future[ServerConnection] = (
            asyncio.get_running_loop().create_future()
        )
        replies: asyncio.Queue[str] = asyncio.Queue()

        async def negotiate(request: httpx2.Request) -> httpx2.Response:
            body = json.loads(request.content)
            offer = RTCSessionDescription(sdp=body["transport"]["sdp"], type="offer")
            await peer.setRemoteDescription(offer)
            answer = await peer.createAnswer()
            await peer.setLocalDescription(answer)
            assert peer.localDescription is not None
            return httpx2.Response(
                200,
                json={
                    "session": {"id": "test-call"},
                    "transport": {"type": "webrtc", "sdp": peer.localDescription.sdp},
                },
            )

        async def sideband(socket: ServerConnection) -> None:
            connection.set_result(socket)
            async for data in socket:
                command = json.loads(data)
                if command["type"] == "session.commentary.append":
                    replies.put_nowait(command["content"])
                if command["type"] == "session.close":
                    await socket.send(
                        json.dumps(
                            {
                                "type": "session.closed",
                                "event_id": "closed",
                                "reason": "close_requested",
                                "usage": {"seconds": 2},
                                "session": {},
                            }
                        )
                    )
                    return

        async with asyncio.timeout(15), AsyncExitStack() as resources:
            resources.push_async_callback(peer.close)
            listener = serve(sideband, "127.0.0.1", 0)
            server = await resources.enter_async_context(listener)
            port = server.sockets[0].getsockname()[1]
            transport = httpx2.MockTransport(negotiate)
            http_client = DefaultAsyncHttpxClient(transport=transport)
            openai = AsyncOpenAI(
                api_key="offline",
                websocket_base_url=f"ws://127.0.0.1:{port}/v1",
                http_client=http_client,
                max_retries=0,
            )
            await resources.enter_async_context(openai)
            locate = _Locate()
            response = call(_Locate.locate)
            model = ScriptedModel([response, "In the kitchen."])
            agent = Agent(model=model, plugins=[locate])
            store = ThreadStore(tmp_path / "live.sqlite3")
            await resources.enter_async_context(store)
            thread = LiveThread(agent, store)
            voice = VoiceAgent(thread, client=openai)
            turns = LiveTurns(
                voice, speech_start_timeout_seconds=3, announcement_voice=_announcements
            )
            resources.push_async_callback(turns.close)
            events = turns.events()
            audio = turns.output_audio()
            request = backend.StartTurn(ActivationKind.WAKE_WORD, room_id="kitchen")
            started = await turns.start_turn(request)
            microphone = AudioFrame(0, _SIGNAL)
            await turns.send_input(started.turn, microphone)
            await turns.end_input(started.turn, 1)
            assert isinstance(await anext(events), backend.ConversationStarted)
            socket = await connection
            remote = peer.getReceivers()[0].track
            assert remote is not None
            while True:
                frame = await remote.recv()
                if isinstance(frame, MediaFrame) and frame.to_ndarray().max() > 200:
                    break
            await socket.send(
                json.dumps(
                    {
                        "type": "session.input_transcript.delta",
                        "event_id": "heard",
                        "start_ms": 0,
                        "end_ms": 500,
                        "delta": "Where am I?",
                    }
                )
            )
            assert isinstance(await anext(events), backend.InputSpeechStarted)
            await socket.send(
                json.dumps(
                    {
                        "type": "session.delegation.created",
                        "event_id": "work",
                        "offset_ms": 500,
                        "delegation": {
                            "id": "job",
                            "type": "delegation",
                            "target": "client",
                        },
                    }
                )
            )
            assert isinstance(await anext(events), backend.TranscriptCompleted)
            assert isinstance(await anext(events), backend.AssistantToolStarted)
            assert isinstance(await anext(events), backend.AssistantToolCompleted)
            assert await replies.get() == "In the kitchen."
            assert any(
                message.text == "kitchen" for message in model.requests[-1].messages
            )
            reply.append(_SIGNAL)
            assert isinstance(await anext(events), backend.AssistantTextStarted)
            received = bytearray()
            async for item in audio:
                assert item.turn == started.turn
                if isinstance(item, backend.BackendAudioEnd):
                    break
                received.extend(item.pcm)
            assert any(received)
            await turns.playback_completed(started.turn)
            assert isinstance(await anext(events), backend.TurnCompleted)
            follow_up = await anext(events)
            assert isinstance(follow_up, backend.TurnStarted)
            await socket.send(
                json.dumps(
                    {
                        "type": "session.input_transcript.delta",
                        "event_id": "again",
                        "start_ms": 2000,
                        "end_ms": 2200,
                        "delta": "Repeat that.",
                    }
                )
            )
            assert isinstance(await anext(events), backend.InputSpeechStarted)
            reply.append(_SIGNAL)
            assert isinstance(await anext(events), backend.TranscriptCompleted)
            assert isinstance(await anext(events), backend.AssistantTextStarted)
            interruption = backend.Interruption(5, 0)
            await turns.interrupt(follow_up.turn, interruption)
            correction = backend.StartTurn(ActivationKind.BARGE_IN, room_id="kitchen")
            replacement = await turns.start_turn(correction)
            await turns.playback_completed(follow_up.turn)
            with pytest.raises(backend.TurnAlreadyActiveError):
                await turns.start_turn(request)
            discarded = await anext(events)
            assert isinstance(discarded, backend.TurnDiscarded)
            assert discarded.turn == replacement.turn
            assert isinstance(await anext(events), backend.ConversationEnded)
            assert thread.thread_id is None
            saved = await store.latest_thread(scope="room:kitchen")
            assert saved is not None
            assert saved.message_count >= 2
            assert await store.latest_thread() is None

    asyncio.run(run())


def test_failed_connection_releases_the_thread_for_the_next_activation():
    pytest.importorskip("aiortc", reason="Requires the openai-live extra")
    from cara.extensions.openai_live.turns import LiveTurns

    def reject(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(403, json={"error": {"message": "Access denied"}})

    async def run() -> None:
        transport = httpx2.MockTransport(reject)
        http_client = DefaultAsyncHttpxClient(transport=transport)
        openai = AsyncOpenAI(api_key="offline", http_client=http_client, max_retries=0)
        model = ScriptedModel([])
        agent = Agent(model=model)
        thread = LiveThread(agent)
        voice = VoiceAgent(thread, client=openai)
        turns = LiveTurns(
            voice, speech_start_timeout_seconds=3, announcement_voice=_announcements
        )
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
    pytest.importorskip("aiortc", reason="Requires the openai-live extra")
    from cara.extensions.openai_live.turns import LiveTurns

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
