import asyncio
import json
import logging
from base64 import b64decode, b64encode
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from unittest.mock import AsyncMock

import httpx2
import numpy as np
import pytest
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from av import AudioFrame as MediaFrame, VideoFrame
from harnessed import Agent, Inject, Plugin, Service, ToolContext, tool
from harnessed.kernel import Scope
from harnessed.models import (
    ImagePart,
    InputOrigin,
    SystemMessage,
    ToolMessage,
    UserMessage,
)
from harnessed.openai_live import VoiceAgent, VoiceEndReason
from harnessed.testing import ScriptedModel, call
from openai import AsyncOpenAI, DefaultAsyncHttpxClient
from websockets.asyncio.server import ServerConnection, serve

from cara import Conversation
from cara.audio import AudioFrame
from cara.conversations import ConversationHistory, ConversationStore
from cara.devices import LiveCameras, VideoSource
from cara.devices.camera.frames import encode_jpeg
from cara.situation import VOICE_ORIGIN
from cara.voice import ActivationKind, backend
from cara.voice.openai_live import (
    GuestAccess,
    LiveTransport,
    OpenAILive,
    OpenAILiveSettings,
    VoiceEffect,
    attach_live,
)
from cara.voice.openai_live.effect import MetallicVoice
from cara.voice.openai_live.guest import SpeakerCheck
from cara.voice.openai_live.media import MicrophoneTrack, connect
from cara.voice.openai_live.turns import LiveTurns
from cara.voice.openai_live.video import LiveVideo, VideoSessions
from cara.voice.speech_detection import SileroVoiceActivityDetector
from cara.workspace.memory import SOUL, Memory

_SIGNAL = b"\x00\x18\x00\x18\x00\xe8\x00\xe8" * 640


class _Locate(Plugin):
    @tool(description="Identify the room.", readonly=True)
    async def locate(self, context: Inject[ToolContext]) -> str:
        await context.progress("Checking the room.")
        origin = VOICE_ORIGIN.get()
        return origin.room_id if origin is not None else "unknown"


@pytest.mark.parametrize("transport", list(LiveTransport))
async def test_live_audio_delegates_with_the_source_room_and_reuses_the_call(
    tmp_path, transport, caplog
):
    caplog.set_level(logging.INFO, logger="cara.voice.openai_live")
    peer = _LivePeer()
    async with asyncio.timeout(15), AsyncExitStack() as resources:
        openai = await resources.enter_async_context(_live_client(peer))
        locate = _Locate()
        response = call(_Locate.locate)
        model = ScriptedModel([response, "In the kitchen."])
        agent = Agent(model=model, plugins=[locate])
        store = ConversationStore(tmp_path / "live.sqlite3")
        await resources.enter_async_context(store)
        conversation = Conversation(agent, store)
        turns = _live_turns(conversation, openai, transport)
        resources.push_async_callback(turns.close)
        events = turns.events()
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
        assert await peer.thinking.get() == "Checking the room."
        assert await peer.commentary.get() == "In the kitchen."
        assert any(message.text == "kitchen" for message in model.requests[-1].messages)
        await peer.speak()
        await _expect(events, backend.AssistantTextStarted)
        assert any(await _spoken_audio(turns.output_audio(), turn))
        await turns.playback_completed(turn)
        await _expect(events, backend.TurnCompleted)
        follow_up = await anext(events)
        assert isinstance(follow_up, backend.TurnStarted)
        await peer.transcribe("Repeat that.", start_ms=2000, end_ms=2200)
        await _expect(events, backend.InputSpeechStarted)
        await peer.speak()
        await _expect(events, backend.TranscriptCompleted, backend.AssistantTextStarted)
        interruption = backend.Interruption(5, 0)
        await turns.interrupt(follow_up.turn, interruption)
        correction = backend.StartTurn(ActivationKind.BARGE_IN, room_id="kitchen")
        replacement = await turns.start_turn(correction)
        assert "interrupted" in await peer.thinking.get()
        await turns.playback_completed(follow_up.turn)
        with pytest.raises(backend.TurnAlreadyActiveError):
            await turns.start_turn(request)
        await _expect_idle_timeout(events, replacement.turn)
        assert conversation.session_id is None
        (saved,) = await store.recent_conversations(1)
        messages = await store.messages(saved.conversation_id, offset=0, limit=10)
        assert [m.text for m in messages] == ["Where am I?", "Repeat that."]
        assert caplog.text.count("billable seconds=2") == 1


@pytest.mark.parametrize("move_during_reply", [True, False])
async def test_a_voice_only_exchange_reaches_both_models_in_another_room(
    tmp_path, monkeypatch, move_during_reply
):
    peer = _LivePeer()
    model = ScriptedModel(["Backend result."])
    store = ConversationStore(tmp_path / "live.sqlite3")
    conversation = Conversation(Agent(model=model), store)
    live = OpenAILive(OpenAILiveSettings(), persona_key=SOUL, language="en")
    async with (
        asyncio.timeout(15),
        store,
        _live_server(peer, monkeypatch),
        Scope() as scope,
    ):
        await scope.install(
            [Service(Conversation, conversation), live], strict=True, settle=True
        )
        turns = scope[backend.VoiceBackend]
        office = backend.StartTurn(ActivationKind.WAKE_WORD, room_id="office")
        turn = await turns.start_turn(office)
        await peer.started.get()
        first_session = conversation.session_id
        await peer.transcribe("Which city?", start_ms=0, end_ms=500)
        await peer.say("Barcelona.")
        assert any(await _spoken_audio(turns.output_audio(), turn.turn))
        destination = "kitchen" if move_during_reply else None
        await turns.playback_completed(turn.turn, follow_up_room=destination)
        assert not model.requests

        events = turns.events()
        await _expect(
            events,
            backend.ConversationStarted,
            backend.InputSpeechStarted,
            backend.TranscriptCompleted,
            backend.AssistantTextStarted,
            backend.TurnCompleted,
        )
        follow_up = await anext(events)
        assert isinstance(follow_up, backend.TurnStarted)
        if move_during_reply:
            next_turn = follow_up.turn
        else:
            await turns.interrupt(follow_up.turn, None)
            kitchen = backend.StartTurn(ActivationKind.WAKE_WORD, room_id="kitchen")
            next_turn = (await turns.start_turn(kitchen)).turn
        started = await peer.started.get()
        assert conversation.session_id != first_session
        _check_call_history(started["input"])

        await peer.ask("How far is that?", offset_ms=500)
        assert await peer.commentary.get() == "Backend result."
        (request,) = model.requests
        texts = [m.text for m in request.messages]
        assert "Source room of this interaction: kitchen" in texts
        assert any("Which city?" in text and "Barcelona." in text for text in texts)
        await peer.say("About 500 miles.")
        assert any(await _spoken_audio(turns.output_audio(), next_turn))
        await turns.playback_completed(next_turn)
        exchanges = await store.recent_dialogue(5)
        assert [e.reply for e in exchanges] == ["Barcelona.", "About 500 miles."]
        assert len(await store.search("Barcelona", limit=10)) == 1
        assert not await store.search("Backend result", limit=10)


def _check_call_history(history: object) -> None:
    assert isinstance(history, list)
    user, reply, current = history
    assert user["role"] == "user"
    assert "office] User: Which city?" in user["content"][0]["text"]
    assert reply["role"] == "assistant"
    assert reply["content"][0]["text"] == "Barcelona."
    assert "microphone is in kitchen" in current["content"][0]["text"]


async def test_explicit_reset_ends_the_live_call_and_keeps_history(
    tmp_path, monkeypatch
):
    peer = _LivePeer()
    store = ConversationStore(tmp_path / "live.sqlite3")
    model = ScriptedModel([call(ConversationHistory.reset_context), "Done."])
    agent = Agent(
        model=model, plugins=[Service(ConversationStore, store), ConversationHistory()]
    )
    conversation = Conversation(agent, store)
    live = OpenAILive(OpenAILiveSettings(), persona_key=SOUL, language="en")
    async with (
        asyncio.timeout(15),
        store,
        _live_server(peer, monkeypatch),
        Scope() as scope,
    ):
        await scope.install(
            [Service(Conversation, conversation), live], strict=True, settle=True
        )
        turns = scope[backend.VoiceBackend]
        turn = await turns.start_turn(backend.StartTurn(ActivationKind.WAKE_WORD))
        await peer.started.get()
        await peer.ask("Start over please.", offset_ms=500)
        assert await peer.commentary.get() == "Done."
        await peer.say("A fresh start.")
        assert any(await _spoken_audio(turns.output_audio(), turn.turn))
        await turns.playback_completed(turn.turn)
        assert conversation.session_id is None
        assert await store.recent_dialogue(5) == ()
        assert len(await store.search("please", limit=1)) == 1


async def test_speech_after_the_warning_still_reaches_the_live_call():
    peer = _LivePeer()
    conversation = Conversation(Agent(model=ScriptedModel([])))
    async with _live_conversation(peer, conversation) as turns:
        events = turns.events()
        request = backend.StartTurn(ActivationKind.WAKE_WORD)
        turn = (await turns.start_turn(request)).turn
        await _expect(events, backend.ConversationStarted)
        warning = await anext(events)
        assert isinstance(warning, backend.InputTimeoutWarning)
        assert warning.turn == turn
        assert warning.expires_at - asyncio.get_running_loop().time() == pytest.approx(
            2, abs=0.25
        )

        await peer.transcribe("Still here.", start_ms=1200, end_ms=1600)
        assert await anext(events) == backend.InputSpeechStarted(turn)
        await peer.speak()
        await _expect(events, backend.TranscriptCompleted, backend.AssistantTextStarted)
        assert any(await _spoken_audio(turns.output_audio(), turn))


async def test_the_metallic_voice_spans_a_reply_and_starts_fresh_with_the_next(
    monkeypatch,
):
    peer = _LivePeer()
    conversation = Conversation(Agent(model=ScriptedModel([])))
    live = OpenAILive(
        OpenAILiveSettings(),
        persona_key=SOUL,
        language=None,
        voice_effect=VoiceEffect.METALLIC,
    )
    async with asyncio.timeout(15), _live_server(peer, monkeypatch), Scope() as scope:
        conversations = Service(Conversation, conversation)
        await scope.install([conversations, live], strict=True, settle=True)
        turns = scope[backend.VoiceBackend]
        events, audio = turns.events(), turns.output_audio()
        metallic = MetallicVoice(turns.output_format.sample_rate).apply(_SIGNAL * 2)
        request = backend.StartTurn(ActivationKind.WAKE_WORD)
        started = await turns.start_turn(request)
        await peer.started.get()
        await _expect(events, backend.ConversationStarted)
        turn = started.turn
        for start_ms in (0, 2000):
            await peer.transcribe("Hallo", start_ms=start_ms, end_ms=start_ms + 500)
            await _expect(events, backend.InputSpeechStarted)
            await peer.speak()
            await peer.speak()
            await _expect(
                events, backend.TranscriptCompleted, backend.AssistantTextStarted
            )
            assert await _spoken_audio(audio, turn) == metallic
            await turns.playback_completed(turn)
            await _expect(events, backend.TurnCompleted)
            follow_up = await anext(events)
            assert isinstance(follow_up, backend.TurnStarted)
            turn = follow_up.turn


async def test_live_and_backend_share_only_the_current_calls_persona(
    tmp_path, monkeypatch
):
    soul = tmp_path / "SOUL.md"
    soul.write_text("You are Iris. Speak softly.", encoding="utf-8")
    (tmp_path / "USER.md").write_text("Private profile detail.", encoding="utf-8")
    peer = _LivePeer()
    model = ScriptedModel(["Done."])
    agent = Agent(model=model, plugins=[Memory(tmp_path), _Locate()])
    conversation = Conversation(agent)
    conversations = Service(Conversation, conversation)
    settings = OpenAILiveSettings.model_validate({"voice": {"id": "voice_example"}})
    live = OpenAILive(
        settings,
        persona_key=SOUL,
        language="en",
    )
    async with asyncio.timeout(15), _live_server(peer, monkeypatch), Scope() as scope:
        await scope.install([conversations, live], strict=True, settle=True)
        turns = scope[backend.VoiceBackend]
        request = backend.StartTurn(ActivationKind.WAKE_WORD, room_id="kitchen")
        first = await turns.start_turn(request)
        started = await peer.started.get()
        assert started["audio"] == {
            "format": {"type": "audio/pcm", "rate": 24_000},
            "output": {"voice": {"id": "voice_example"}},
        }
        instructions = started["instructions"]
        assert isinstance(instructions, str)
        assert instructions.count("You are Iris. Speak softly.") == 1
        assert "Private profile detail." not in json.dumps(started)
        assert "kitchen" in json.dumps(started["input"])
        assert "Identify the room." in instructions
        assert "start_live_video" not in instructions
        assert "Backchannel policy:" in instructions
        assert "Interruption policy:" in instructions
        assert "Delegation policy:" in instructions
        soul.write_text("You are Jules. Speak briskly.", encoding="utf-8")
        await peer.ask("Lights off", offset_ms=500)
        assert await peer.commentary.get() == "Done."
        system = "\n".join(
            item.text
            for item in model.requests[0].messages
            if isinstance(item, SystemMessage)
        )
        assert system.count("You are Iris. Speak softly.") == 1
        assert "Private profile detail." in system
        await turns.interrupt(first.turn, None)

        await turns.start_turn(request)
        second = await peer.started.get()
        updated = second["instructions"]
        assert isinstance(updated, str)
        assert "You are Jules. Speak briskly." in updated
        assert "You are Iris" not in updated


@pytest.mark.parametrize(
    ("confirmed", "first_result", "repeat_result"),
    [
        (True, "passkey was verified", "passkey was verified"),
        (False, "failed", "unavailable"),
    ],
)
async def test_voice_match_and_passkey_apply_to_one_turn_without_owner_access(
    tmp_path, monkeypatch, confirmed, first_result, repeat_result
):
    peer = _LivePeer()
    store = ConversationStore(tmp_path / "live.sqlite3")
    owner = Agent(model=ScriptedModel([]), plugins=[_Locate(), Memory(tmp_path)])
    conversation = Conversation(owner, store)
    model = ScriptedModel(
        [
            call(SpeakerCheck.identify_speaker),
            call(SpeakerCheck.verify_owner),
            call(SpeakerCheck.verify_owner),
            "Checked.",
            call(SpeakerCheck.identify_speaker),
            call(SpeakerCheck.verify_owner),
            "I don't know.",
        ]
    )
    verify = AsyncMock(return_value=confirmed)
    guest = GuestAccess(
        Agent(model=model),
        lambda pcm: "Alex" if any(pcm) else None,
        verify_passkey=verify,
    )
    live = OpenAILive(
        OpenAILiveSettings(), persona_key=SOUL, language="en", guest_access=guest
    )
    monkeypatch.setattr(
        SileroVoiceActivityDetector,
        "speech_probability",
        lambda _, data: float(any(data)),
    )
    async with (
        asyncio.timeout(15),
        store,
        _live_server(peer, monkeypatch),
        Scope() as scope,
    ):
        async with conversation.session():
            await conversation.record_exchange("Private detail", "Secret", "office")
        await scope.install(
            [Service(Conversation, conversation), live], strict=True, settle=True
        )
        turns = scope[backend.VoiceBackend]
        request = backend.StartTurn(ActivationKind.WAKE_WORD, room_id="office")
        started = await turns.start_turn(request)
        first = await peer.started.get()
        assert "Private detail" not in json.dumps(first)
        assert "Identify the room" not in json.dumps(first)
        assert "identify_speaker" in json.dumps(first)
        await turns.send_input(started.turn, AudioFrame(0, _SIGNAL * 12))
        assert "Alex" in await peer.instructions.get()
        await peer.ask("Do you recognize my voice? Verify me.", offset_ms=2000)
        assert await peer.commentary.get() == "Checked."
        results = [
            item.text
            for item in model.requests[-1].messages
            if isinstance(item, ToolMessage)
        ]
        assert "Possible voice match: Alex" in results[0]
        assert first_result in results[1]
        assert repeat_result in results[2]
        await peer.say("Checked.")
        assert any(await _spoken_audio(turns.output_audio(), started.turn))
        await turns.playback_completed(started.turn)
        second = await peer.started.get()
        assert "Alex" not in json.dumps(second)
        await peer.ask("And me?", offset_ms=500)
        assert await peer.commentary.get() == "I don't know."
        texts = [m.text for m in model.requests[-1].messages]
        assert any("Unknown speaker" in text for text in texts)
        assert any("No voice match" in text for text in texts)
        verify.assert_awaited_once()
        assert all("Alex" not in text and "Secret" not in text for text in texts)
        assert [e.user for e in await store.recent_dialogue(5)] == ["Private detail"]


async def test_interrupting_an_announcement_cannot_inherit_the_private_agent(
    monkeypatch,
):
    peer = _LivePeer()
    owner = Agent(model=ScriptedModel([]), plugins=[_Locate()])
    conversation = Conversation(owner)
    guest = GuestAccess(Agent(model=ScriptedModel([])), lambda _: None)
    live = OpenAILive(
        OpenAILiveSettings(), persona_key=SOUL, language="en", guest_access=guest
    )
    async with asyncio.timeout(15), _live_server(peer, monkeypatch), Scope() as scope:
        await scope.install(
            [Service(Conversation, conversation), live], strict=True, settle=True
        )
        turns = scope[backend.VoiceBackend]
        notice = await turns.start_assistant_turn("Your reminder.", verbatim=True)
        private = await peer.started.get()
        assert "Identify the room" in json.dumps(private)
        assert "Your reminder." in await peer.instructions.get()
        await turns.interrupt(notice.turn, backend.Interruption(5, 0))
        await turns.start_turn(backend.StartTurn(ActivationKind.BARGE_IN))
        public = await peer.started.get()
        assert "Identify the room" not in json.dumps(public)
        assert "Your reminder." not in json.dumps(public)
        assert "identify_speaker" in json.dumps(public)
        assert conversation.session_id is None


async def test_websocket_settings_and_rejected_reply_release_the_room(monkeypatch):
    peer = _LivePeer(reject_reply=True)
    model = ScriptedModel(["Done."])
    agent = Agent(model=model)
    conversation = Conversation(agent)
    conversations = Service(Conversation, conversation)
    settings = OpenAILiveSettings(speech_eagerness="low", acknowledgement_delay_ms=850)
    live = OpenAILive(
        settings,
        persona_key=SOUL,
        language="de",
    )
    async with (
        asyncio.timeout(15),
        _live_server(peer, monkeypatch),
        Scope() as scope,
    ):
        await scope.install([conversations, live], strict=True, settle=True)
        turns = scope[backend.VoiceBackend]
        events = turns.events()
        request = backend.StartTurn(ActivationKind.WAKE_WORD, room_id="kitchen")
        started = await turns.start_turn(request)
        await _expect(events, backend.ConversationStarted)
        session = await peer.started.get()
        instructions = session["instructions"]
        assert isinstance(instructions, str)
        assert "You are Cara" in instructions
        assert "'de'" in instructions
        assert session["audio"] == {
            "format": {"type": "audio/pcm", "rate": 24_000},
            "output": {"voice": "juni"},
        }
        assert session["speech_eagerness"] == "low"
        assert session["delegation"] == {
            "type": "client",
            "acknowledgement_delay_ms": 850,
        }
        await peer.transcribe("Lights off", start_ms=0, end_ms=500)
        await peer.delegate(offset_ms=500)
        await _expect(events, backend.InputSpeechStarted, backend.TranscriptCompleted)
        failure = await anext(events)
        assert isinstance(failure, backend.TurnFailed)
        assert failure.turn == started.turn
        assert "reply_rejected" in failure.message
        await _expect(events, backend.ConversationEnded)
        assert conversation.session_id is None
        assert len(model.requests) == 1


async def test_existing_call_delegates_speech_and_a_frame_without_local_audio(
    monkeypatch,
):
    peer = _LivePeer()
    model = ScriptedModel(["A pixel."])
    agent = Agent(model=model)
    conversation = Conversation(agent)
    async with (
        asyncio.timeout(15),
        _live_server(peer, monkeypatch),
        asyncio.TaskGroup() as group,
    ):
        listener = group.create_task(attach_live(conversation, "existing"))
        await peer.transcribe("What do you see?", start_ms=0, end_ms=800)
        await peer.delegate(offset_ms=800, frames=1)
        await peer.send_picture()
        assert await peer.commentary.get() == "A pixel."
        await peer.hang_up("remote_hangup")
    assert listener.result().reason is VoiceEndReason.USER_LEFT
    assert conversation.session_id is None
    assert peer.started.empty()
    (message,) = [
        item
        for item in model.requests[0].messages
        if isinstance(item, UserMessage) and item.origin is InputOrigin.USER
    ]
    assert message.text == "What do you see?"
    assert isinstance(message.content[1], ImagePart)


async def test_video_tools_share_stop_and_restart_on_the_same_call():
    peer = _LivePeer()
    camera = _Camera()
    start = call(LiveVideo.start_live_video)
    stop = call(LiveVideo.stop_live_video)
    restart = call(LiveVideo.start_live_video)
    model = ScriptedModel([start, "On.", stop, "Off.", restart, "Back on."])
    agent = Agent(model=model)
    conversation = Conversation(agent)
    cameras = LiveCameras({})
    cameras.register("desktop", lambda: {"webcam": VideoSource(camera.frames)})
    sessions = VideoSessions(conversation, cameras)
    settings = OpenAILiveSettings(video=True)
    microphone = MicrophoneTrack()
    async with asyncio.timeout(30), _live_client(peer) as openai:
        voice = VoiceAgent(sessions, client=openai)
        async with connect(voice, microphone, settings) as active:
            assert camera.opened == 0
            assert "start_live_video" in active.stream.session.tools
            await peer.ask("Turn the camera on.", offset_ms=500)
            assert await peer.commentary.get() == "On."
            assert "started" in await peer.instructions.get()
            await peer.see_color(2)
            await peer.ask("Stop sharing.", offset_ms=2500)
            assert await peer.commentary.get() == "Off."
            assert "camera is off" in await peer.instructions.get()
            assert camera.closed == 1
            microphone.append(_SIGNAL)
            await peer.hear_the_microphone()
            await peer.ask("Share again.", offset_ms=4500)
            assert await peer.commentary.get() == "Back on."
            await peer.see_color(0)
        assert camera.opened == camera.closed == 2
        assert conversation.session_id is None
        async with conversation.session() as ordinary:
            assert "start_live_video" not in ordinary.tools


async def test_camera_switch_keeps_the_call_and_releases_the_old_view_only_on_success():
    peer = _LivePeer()
    camera = _Camera()
    overhead_closed = asyncio.Event()

    async def overhead() -> AsyncGenerator[bytes]:
        pixels = np.zeros((144, 192, 3), dtype=np.uint8)
        pixels[:, :, 1] = 255
        jpeg = encode_jpeg(pixels)
        try:
            while True:
                yield jpeg
        finally:
            overhead_closed.set()

    cameras = LiveCameras({})
    cameras.register("desktop", lambda: {"webcam": VideoSource(camera.frames)})
    cameras.register(
        "pi",
        lambda: {
            "overhead": VideoSource(overhead, "Workbench"),
            "busy": VideoSource(_offline_camera),
        },
    )
    model = ScriptedModel(
        [
            call(LiveVideo.list_cameras),
            call(LiveVideo.start_live_video),
            "Which camera?",
            call(LiveVideo.start_live_video, source="desktop.webcam"),
            "Desktop.",
            call(LiveVideo.switch_live_video, source="pi.busy"),
            "Busy.",
            call(LiveVideo.switch_live_video, source="pi.overhead"),
            "Pi.",
            call(LiveVideo.stop_live_video),
            "Off.",
        ]
    )
    agent = Agent(model=model)
    conversation = Conversation(agent)
    sessions = VideoSessions(conversation, cameras)
    settings = OpenAILiveSettings(video=True)
    microphone = MicrophoneTrack()
    async with asyncio.timeout(30), _live_client(peer) as openai:
        voice = VoiceAgent(sessions, client=openai)
        async with connect(voice, microphone, settings):
            await peer.ask("Which cameras can I use?", offset_ms=500)
            assert await peer.commentary.get() == "Which camera?"
            listing, ambiguous = [
                item
                for item in model.requests[-1].messages
                if isinstance(item, ToolMessage)
            ]
            assert json.loads(listing.text)["cameras"]["pi.overhead"] == "Workbench"
            assert ambiguous.is_error
            assert camera.opened == 0
            await peer.ask("Share the desktop.", offset_ms=2500)
            assert await peer.commentary.get() == "Desktop."
            assert "desktop.webcam" in await peer.instructions.get()
            await peer.see_color(2)
            await peer.ask("Switch to the busy camera.", offset_ms=4500)
            assert await peer.commentary.get() == "Busy."
            assert camera.closed == 0
            await peer.see_color(2)
            await peer.ask("Switch to overhead.", offset_ms=6500)
            assert await peer.commentary.get() == "Pi."
            assert "pi.overhead" in await peer.instructions.get()
            await peer.see_color(1)
            assert camera.closed == 1
            microphone.append(_SIGNAL)
            await peer.hear_the_microphone()
            await peer.ask("Stop sharing.", offset_ms=8500)
            assert await peer.commentary.get() == "Off."
            assert overhead_closed.is_set()


async def test_unavailable_live_camera_leaves_audio_connected():
    peer = _LivePeer()
    start = call(LiveVideo.start_live_video)
    model = ScriptedModel([start, "Camera unavailable."])
    agent = Agent(model=model)
    conversation = Conversation(agent)
    cameras = LiveCameras({})
    cameras.register("desktop", lambda: {"webcam": VideoSource(_offline_camera)})
    sessions = VideoSessions(conversation, cameras)
    settings = OpenAILiveSettings(video=True)
    microphone = MicrophoneTrack()
    async with asyncio.timeout(20), _live_client(peer) as openai:
        voice = VoiceAgent(sessions, client=openai)
        async with connect(voice, microphone, settings):
            await peer.ask("Turn the camera on.", offset_ms=500)
            assert await peer.commentary.get() == "Camera unavailable."
            (result,) = [
                message
                for message in model.requests[-1].messages
                if isinstance(message, ToolMessage)
            ]
            assert result.is_error
            assert "Could not start the camera" in result.text
            microphone.append(_SIGNAL)
            await peer.hear_the_microphone()


async def test_failed_connection_releases_the_conversation_for_the_next_activation():
    def reject(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(403, json={"error": {"message": "Access denied"}})

    transport = httpx2.MockTransport(reject)
    http_client = DefaultAsyncHttpxClient(transport=transport)
    openai = AsyncOpenAI(api_key="offline", http_client=http_client, max_retries=0)
    model = ScriptedModel([])
    agent = Agent(model=model)
    conversation = Conversation(agent)
    turns = _live_turns(conversation, openai, LiveTransport.WEBRTC)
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
        assert conversation.session_id is None
        second = await turns.start_turn(request)
        assert second.turn != first.turn
        await turns.close()
        assert isinstance(await anext(events), backend.ConversationStarted)
        assert isinstance(await anext(events), backend.ConversationEnded)
        assert isinstance(await anext(events), backend.SessionClosed)


async def test_an_interruption_tells_gpt_live_which_words_were_heard():
    peer = _LivePeer()
    conversation = Conversation(Agent(model=ScriptedModel([])))
    async with _live_conversation(peer, conversation) as turns:
        events = turns.events()
        request = backend.StartTurn(ActivationKind.WAKE_WORD)
        turn = (await turns.start_turn(request)).turn
        await peer.started.get()
        await peer.transcribe("What is two plus three?", start_ms=0, end_ms=500)
        await _expect(events, backend.ConversationStarted, backend.InputSpeechStarted)
        await peer.say("Five. That is two plus three.")
        reply = await _spoken_audio(turns.output_audio(), turn)
        played_seconds = 0.55 * len(reply) / (24_000 * 2)

        await turns.interrupt(turn, backend.Interruption(5, played_seconds))
        await turns.start_turn(backend.StartTurn(ActivationKind.BARGE_IN))

        notice = await peer.thinking.get()
        assert 'heard your reply only up to "Five. That is"' in notice
    async with conversation.session():
        (exchange,) = conversation.recent_dialogue
        assert exchange.user == "What is two plus three?"
        assert exchange.reply == "Five. That is"


async def test_a_reminder_is_phrased_by_the_agent_and_leaves_room_for_an_answer():
    peer = _LivePeer()
    model = ScriptedModel(["Time for your tea."])
    conversation = Conversation(Agent(model=model))
    async with _live_conversation(peer, conversation) as turns:
        events = turns.events()
        started = await turns.start_assistant_turn("Reminder: tea")
        assert await peer.commentary.get() == "Time for your tea."
        (request,) = model.requests
        (prompt,) = [m for m in request.messages if m.text == "Reminder: tea"]
        assert isinstance(prompt, UserMessage)
        assert prompt.origin is not InputOrigin.USER
        await peer.speak()
        assert any(await _spoken_audio(turns.output_audio(), started.turn))
        await turns.playback_completed(started.turn)
        await _expect(
            events,
            backend.ConversationStarted,
            backend.AssistantTextStarted,
            backend.TurnCompleted,
            backend.TurnStarted,
        )


async def test_an_announcement_is_read_out_word_for_word_and_ends_the_call():
    peer = _LivePeer()
    model = ScriptedModel([])
    conversation = Conversation(Agent(model=model))
    async with _live_conversation(peer, conversation) as turns:
        events = turns.events()
        started = await turns.start_assistant_turn(
            "Dinner is ready.", room_id="hall", follow_up=False, verbatim=True
        )
        assert "<say>Dinner is ready.</say>" in await peer.instructions.get()
        await peer.speak()
        assert any(await _spoken_audio(turns.output_audio(), started.turn))
        await turns.playback_completed(started.turn)
        await _expect(
            events,
            backend.ConversationStarted,
            backend.AssistantTextStarted,
            backend.TurnCompleted,
        )
        assert await anext(events) == backend.ConversationEnded("completed")
        assert not model.requests
        assert conversation.session_id is None


async def test_a_rejected_announcement_fails_instead_of_getting_lost():
    peer = _LivePeer(reject_reply=True)
    conversation = Conversation(Agent(model=ScriptedModel([])))
    async with _live_conversation(peer, conversation) as turns:
        events = turns.events()
        started = await turns.start_assistant_turn(
            "Dinner is ready.", follow_up=False, verbatim=True
        )
        await _expect(events, backend.ConversationStarted)
        assert await anext(events) == backend.TurnFailed(started.turn, "Reply rejected")


def _live_turns(
    conversation: Conversation, client: AsyncOpenAI, transport: LiveTransport
) -> LiveTurns:
    voice = VoiceAgent(conversation, client=client)
    live_settings = OpenAILiveSettings(transport=transport)
    return LiveTurns(
        lambda microphone: connect(voice, microphone, live_settings),
        conversation,
        speech_start_timeout_seconds=3,
    )


async def _speak_a_turn(
    turns: LiveTurns, request: backend.StartTurn
) -> backend.TurnRef:
    started = await turns.start_turn(request)
    microphone = AudioFrame(0, _SIGNAL)
    await turns.send_input(started.turn, microphone)
    await turns.end_input(started.turn, 1)
    return started.turn


async def _expect_idle_timeout(
    events: AsyncIterator[backend.BackendEvent], turn: backend.TurnRef
) -> None:
    warning = await anext(events)
    assert isinstance(warning, backend.InputTimeoutWarning)
    assert warning.turn == turn
    assert await anext(events) == backend.TurnDiscarded(turn)
    assert await anext(events) == backend.ConversationEnded("inactivity")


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


class _Camera:
    def __init__(self) -> None:
        self.opened = 0
        self.closed = 0

    async def frames(self) -> AsyncGenerator[np.ndarray]:
        self.opened += 1
        pixels = np.zeros((144, 192, 3), dtype=np.uint8)
        pixels[:, :, 2 if self.opened == 1 else 0] = 255
        try:
            while True:
                yield pixels
        finally:
            self.closed += 1


def _offline_camera() -> AsyncGenerator[np.ndarray]:
    raise OSError("Camera unavailable")


class _LivePeer:
    def __init__(self, *, reject_reply: bool = False) -> None:
        self._reject_reply = reject_reply
        self._webrtc = False
        self._heard = asyncio.Event()
        configuration = RTCConfiguration(iceServers=[])
        self._connection = RTCPeerConnection(configuration)
        self._voice = MicrophoneTrack()
        self._connection.addTrack(self._voice)
        self._socket: asyncio.Future[ServerConnection] = (
            asyncio.get_running_loop().create_future()
        )
        self.commentary: asyncio.Queue[str] = asyncio.Queue()
        self.thinking: asyncio.Queue[str] = asyncio.Queue()
        self.instructions: asyncio.Queue[str] = asyncio.Queue()
        self.started: asyncio.Queue[dict[str, object]] = asyncio.Queue()

    async def close(self) -> None:
        await self._connection.close()

    async def negotiate(self, request: httpx2.Request) -> httpx2.Response:
        self._webrtc = True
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

    async def handle(self, socket: ServerConnection) -> None:
        self._socket.set_result(socket)
        async for data in socket:
            command = json.loads(data)
            match command["type"]:
                case "session.start":
                    self.started.put_nowait(command["session"])
                    await self._send(
                        {
                            "type": "session.started",
                            "event_id": "started",
                            "session": {"id": "test-call"},
                        }
                    )
                case "session.input_audio.append":
                    if any(b64decode(command["audio"])):
                        self._heard.set()
                case "session.thinking.append":
                    self.thinking.put_nowait(command["content"])
                case "session.instructions.append":
                    self.instructions.put_nowait(command["content"])
                    await self._acknowledge(command)
                case "session.commentary.append":
                    self.commentary.put_nowait(command["content"])
                    await self._acknowledge(command)
                case "session.close":
                    await self.hang_up("close_requested")
                    self._socket = asyncio.get_running_loop().create_future()
                    return

    async def hang_up(self, reason: str) -> None:
        await self._send(
            {
                "type": "session.closed",
                "event_id": "closed",
                "reason": reason,
                "usage": {"seconds": 2},
                "session": {},
            }
        )

    async def hear_the_microphone(self) -> None:
        await self._socket
        if not self._webrtc:
            await self._heard.wait()
            return
        remote = self._connection.getReceivers()[0].track
        assert remote is not None
        while True:
            frame = await remote.recv()
            if isinstance(frame, MediaFrame) and frame.to_ndarray().max() > 200:
                return

    async def see_color(self, channel: int) -> None:
        tracks = [receiver.track for receiver in self._connection.getReceivers()]
        (video,) = [track for track in tracks if track.kind == "video"]
        assert video is not None
        while True:
            frame = await video.recv()
            assert isinstance(frame, VideoFrame)
            pixels = frame.to_ndarray(format="bgr24")
            if pixels[:, :, channel].mean() > 200:
                return

    async def ask(self, text: str, *, offset_ms: int) -> None:
        await self.transcribe(text, start_ms=offset_ms - 500, end_ms=offset_ms)
        await self.delegate(offset_ms=offset_ms)

    async def speak(self) -> None:
        if self._webrtc:
            self._voice.append(_SIGNAL)
        else:
            await self._send(
                {
                    "type": "session.output_audio.delta",
                    "delta": b64encode(_SIGNAL).decode("ascii"),
                }
            )

    async def say(self, text: str) -> None:
        await self._transcript("output", text, start_ms=2500, end_ms=2600)
        await self.speak()

    async def transcribe(self, text: str, *, start_ms: int, end_ms: int) -> None:
        await self._transcript("input", text, start_ms=start_ms, end_ms=end_ms)

    async def _transcript(
        self, direction: str, text: str, *, start_ms: int, end_ms: int
    ) -> None:
        await self._send(
            {
                "type": f"session.{direction}_transcript.delta",
                "event_id": f"{direction}-{start_ms}",
                "start_ms": start_ms,
                "end_ms": end_ms,
                "delta": text,
            }
        )

    async def delegate(self, *, offset_ms: int, frames: int = 0) -> None:
        await self._send(
            {
                "type": "session.delegation.created",
                "event_id": f"work-{offset_ms}",
                "offset_ms": offset_ms,
                "delegation": {
                    "id": f"job-{offset_ms}",
                    "type": "delegation",
                    "target": "client",
                    "video_frame_count": frames,
                },
            }
        )

    async def send_picture(self) -> None:
        await self._send(
            {
                "type": "session.delegation.video.delta",
                "event_id": "picture",
                "delegation_id": "job-800",
                "frame_index": 0,
                "chunk_index": 0,
                "chunk_count": 1,
                "offset_ms": 400,
                "mime_type": "image/png",
                "delta": (
                    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
                    "+A8AAQUBAScY42YAAAAASUVORK5CYII="
                ),
            }
        )

    async def _acknowledge(self, command: Mapping[str, str]) -> None:
        event_id = command["event_id"]
        if not self._reject_reply:
            await self._send(
                {
                    "type": f"{command['type']}ed",
                    "event_id": f"accepted-{event_id}",
                    "client_event_id": event_id,
                    "start_ms": 0,
                    "end_ms": 0,
                }
            )
            return
        await self._send(
            {
                "type": "error",
                "event_id": "rejected",
                "error": {
                    "type": "invalid_request_error",
                    "code": "reply_rejected",
                    "message": "Reply rejected",
                    "client_event_id": event_id,
                },
            }
        )

    async def _send(self, event: Mapping[str, object]) -> None:
        socket = await self._socket
        await socket.send(json.dumps(event))


@asynccontextmanager
async def _live_server(
    peer: _LivePeer, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[None]:
    async with serve(peer.handle, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setenv("OPENAI_API_KEY", "offline")
        monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{port}/v1")
        try:
            yield
        finally:
            await peer.close()


@asynccontextmanager
async def _live_client(peer: _LivePeer) -> AsyncGenerator[AsyncOpenAI]:
    transport = httpx2.MockTransport(peer.negotiate)
    http_client = DefaultAsyncHttpxClient(transport=transport)
    async with serve(peer.handle, "127.0.0.1", 0) as server:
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


@asynccontextmanager
async def _live_conversation(
    peer: _LivePeer, conversation: Conversation
) -> AsyncGenerator[LiveTurns]:
    async with asyncio.timeout(15), _live_client(peer) as openai:
        turns = _live_turns(conversation, openai, LiveTransport.WEBSOCKET)
        try:
            yield turns
        finally:
            await turns.close()
