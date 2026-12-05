"""A node and Cara's hub over a real WebSocket on this machine."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import AsyncExitStack, asynccontextmanager

import pytest
from doubles import RecordingAudioOutput, StreamingAudioInput
from pydantic import SecretStr
from websockets.exceptions import InvalidStatus

from cara.audio import EchoPresence
from cara.extensions.nodes import (
    NodeClient,
    NodeDevices,
    NodeHub,
    NodeOfflineError,
    NodeSettings,
    NodeSpeakerSettings,
    RemoteMicrophone,
    RemoteSpeaker,
)

_TOKEN = "a-token-of-sixteen-characters"
_SPOKEN = b"\x01\x02" * 1_280
_SILENCE = bytes(2 * 1_280)
_WAIT_SECONDS = 5


class _HalfEcho(EchoPresence):
    @property
    def echo_confidence(self) -> float:
        return 0.6


class _StuckSpeaker(RecordingAudioOutput):
    """A speaker that accepts audio and never finishes playing it."""

    async def finish_response(self) -> None:
        await asyncio.Event().wait()


def _hub() -> NodeHub:
    tokens = {"desk": SecretStr(_TOKEN)}
    settings = NodeSettings(host="127.0.0.1", port=0, tokens=tokens)
    return NodeHub(settings)


def _client(hub: NodeHub, devices: NodeDevices, token: str = _TOKEN) -> NodeClient:
    return NodeClient(
        f"ws://127.0.0.1:{hub.port}", node_id="desk", token=token, devices=devices
    )


async def _until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(_WAIT_SECONDS):
        while not condition():
            await asyncio.sleep(0.01)


@asynccontextmanager
async def _joined(hub: NodeHub, devices: NodeDevices) -> AsyncGenerator[None]:
    node_client = _client(hub, devices)
    running = asyncio.create_task(node_client.run())
    try:
        await _until(lambda: hub.link("desk").is_connected)
        yield
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)


def test_cara_hears_what_a_node_captures_and_how_much_of_it_is_echo():
    node_microphone = StreamingAudioInput()
    devices = NodeDevices(microphone=node_microphone, echo_presence=_HalfEcho())

    async def run() -> None:
        async with _hub() as hub, AsyncExitStack() as resources:
            microphone_factory = RemoteMicrophone(hub.link("desk"))
            microphone = await microphone_factory.open(resources)
            await microphone.start()
            async with _joined(hub, devices):
                node_microphone.emit(_SPOKEN)
                async with asyncio.timeout(_WAIT_SECONDS):
                    heard = await anext(microphone.stream_chunks())

            assert heard == _SPOKEN
            assert isinstance(microphone, EchoPresence)
            assert microphone.echo_confidence == pytest.approx(0.6, abs=0.01)

    asyncio.run(run())


def test_a_node_that_is_away_sounds_like_a_silent_room():
    async def run() -> None:
        async with _hub() as hub, AsyncExitStack() as resources:
            microphone_factory = RemoteMicrophone(hub.link("desk"))
            microphone = await microphone_factory.open(resources)
            await microphone.start()
            async with asyncio.timeout(_WAIT_SECONDS):
                heard = await anext(microphone.stream_chunks())

            assert heard == _SILENCE

    asyncio.run(run())


def test_speech_plays_on_the_node_and_ends_once_the_node_has_played_it():
    node_speaker = RecordingAudioOutput()
    devices = NodeDevices(speaker=node_speaker)

    async def run() -> None:
        async with _hub() as hub, AsyncExitStack() as resources:
            speaker_factory = RemoteSpeaker(
                NodeSpeakerSettings(name="desk"), hub.link("desk")
            )
            speaker = await speaker_factory.open(resources)
            async with _joined(hub, devices):
                await speaker.start(sample_rate=24_000, channels=1)
                await speaker.play_chunk(b"speech")
                async with asyncio.timeout(_WAIT_SECONDS):
                    await speaker.wait_for_playout()
                    await speaker.finish_response()

                assert node_speaker.start_formats == [(24_000, 1)]
                assert node_speaker.chunks == [b"speech"]
                assert node_speaker.finish_calls == 1

    asyncio.run(run())


def test_an_interruption_stops_the_speech_on_the_node():
    node_speaker = _StuckSpeaker()
    devices = NodeDevices(speaker=node_speaker)

    async def run() -> None:
        async with _hub() as hub, AsyncExitStack() as resources:
            speaker_factory = RemoteSpeaker(
                NodeSpeakerSettings(name="desk"), hub.link("desk")
            )
            speaker = await speaker_factory.open(resources)
            async with _joined(hub, devices):
                await speaker.start(sample_rate=24_000, channels=1)
                await speaker.play_chunk(b"speech")
                await _until(lambda: node_speaker.chunks == [b"speech"])

                await speaker.clear_buffer()

                await _until(lambda: node_speaker.clear_calls == 1)

    asyncio.run(run())


def test_speech_fails_when_the_node_goes_away_before_it_has_played():
    devices = NodeDevices(speaker=_StuckSpeaker())

    async def run() -> None:
        async with _hub() as hub, AsyncExitStack() as resources:
            link = hub.link("desk")
            speaker_factory = RemoteSpeaker(NodeSpeakerSettings(name="desk"), link)
            speaker = await speaker_factory.open(resources)
            async with _joined(hub, devices):
                await speaker.start(sample_rate=24_000, channels=1)
                await speaker.play_chunk(b"speech")
                finishing = asyncio.create_task(speaker.finish_response())
                await asyncio.sleep(0.05)
            await _until(lambda: not link.is_connected)

            with pytest.raises(NodeOfflineError):
                async with asyncio.timeout(_WAIT_SECONDS):
                    await finishing
            with pytest.raises(NodeOfflineError):
                await speaker.start(sample_rate=24_000, channels=1)

    asyncio.run(run())


def test_a_node_that_returns_after_an_outage_plays_speech_again():
    returned_speaker = RecordingAudioOutput()

    async def run() -> None:
        async with _hub() as hub, AsyncExitStack() as resources:
            link = hub.link("desk")
            speaker_factory = RemoteSpeaker(NodeSpeakerSettings(name="desk"), link)
            speaker = await speaker_factory.open(resources)
            async with _joined(hub, NodeDevices(speaker=RecordingAudioOutput())):
                pass
            await _until(lambda: not link.is_connected)

            async with _joined(hub, NodeDevices(speaker=returned_speaker)):
                await speaker.start(sample_rate=24_000, channels=1)
                await speaker.play_chunk(b"speech")
                async with asyncio.timeout(_WAIT_SECONDS):
                    await speaker.finish_response()

            assert returned_speaker.chunks == [b"speech"]

    asyncio.run(run())


def test_a_node_with_a_wrong_token_is_turned_away():
    async def run() -> None:
        async with _hub() as hub:
            node_client = _client(hub, NodeDevices(), token="not-the-right-token")
            with pytest.raises(InvalidStatus):
                async with asyncio.timeout(_WAIT_SECONDS):
                    await node_client.run()

            assert not hub.link("desk").is_connected

    asyncio.run(run())
