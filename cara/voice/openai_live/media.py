import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, aclosing, asynccontextmanager
from dataclasses import dataclass
from fractions import Fraction

import av
from aiortc import (
    AudioStreamTrack,
    MediaStreamError,
    MediaStreamTrack,
    RTCConfiguration,
    RTCPeerConnection,
    RTCSessionDescription,
)
from harnessed import Session
from harnessed.openai_live import (
    LiveEvent,
    SocketVoiceStream,
    VoiceAgent,
    VoiceStream,
)
from openai.types.live import SessionClosedEvent

from cara.audio import AudioFormat

from .settings import LiveTransport, OpenAILiveSettings
from .video import offer_video, video_connection

logger = logging.getLogger(__name__)

INPUT_FORMAT = AudioFormat()
OUTPUT_FORMAT = AudioFormat(sample_rate=24_000)
_PACKET_SAMPLES = INPUT_FORMAT.sample_rate // 50
_PACKET_BYTES = _PACKET_SAMPLES * INPUT_FORMAT.sample_width
_TIME_BASE = Fraction(1, INPUT_FORMAT.sample_rate)
_CONNECT_SECONDS = 15.0


class MicrophoneTrack(AudioStreamTrack):
    def __init__(self) -> None:
        super().__init__()
        self.on_packet: Callable[[bytes], None] | None = None
        self._pending = bytearray()
        self._started_at: float | None = None
        self._samples = 0

    def append(self, pcm: bytes) -> None:
        self._pending.extend(pcm)

    def clear(self) -> None:
        self._pending.clear()

    async def recv(self) -> av.AudioFrame:
        if self.readyState != "live":
            raise MediaStreamError
        loop = asyncio.get_running_loop()
        if self._started_at is None:
            self._started_at = loop.time()
        due = self._started_at + self._samples / INPUT_FORMAT.sample_rate
        await asyncio.sleep(max(0.0, due - loop.time()))
        packet = self._pending[:_PACKET_BYTES]
        del self._pending[:_PACKET_BYTES]
        frame = av.AudioFrame(format="s16", layout="mono", samples=_PACKET_SAMPLES)
        audio = bytes(packet).ljust(_PACKET_BYTES, b"\0")
        if self.on_packet is not None:
            self.on_packet(audio)
        frame.planes[0].update(audio)
        frame.sample_rate = INPUT_FORMAT.sample_rate
        frame.time_base = _TIME_BASE
        frame.pts = self._samples
        self._samples += _PACKET_SAMPLES
        return frame


@dataclass(frozen=True, slots=True)
class LiveCall:
    stream: VoiceStream | SocketVoiceStream
    audio: AsyncIterator[bytes]


type OpenCall = Callable[[MicrophoneTrack], AbstractAsyncContextManager[LiveCall]]


@asynccontextmanager
async def connect(
    voice_agent: VoiceAgent,
    microphone: MicrophoneTrack,
    live_settings: OpenAILiveSettings,
    *,
    session: Session | None = None,
) -> AsyncGenerator[LiveCall]:
    try:
        if live_settings.transport is LiveTransport.WEBSOCKET:
            connection = _websocket(voice_agent, microphone, session)
        else:
            connection = _webrtc(
                voice_agent, microphone, session, video=live_settings.video
            )
        async with connection as call:
            yield call
    finally:
        microphone.stop()


def observe_usage(event: LiveEvent) -> None:
    if isinstance(event, SessionClosedEvent):
        usage = event.usage
        logger.info(
            "GPT-Live closed (%s), billable seconds=%s, active=%s, paused=%s",
            event.reason,
            usage.seconds,
            usage.active_seconds,
            usage.paused_seconds,
        )


@asynccontextmanager
async def _websocket(
    voice_agent: VoiceAgent, microphone: MicrophoneTrack, session: Session | None
) -> AsyncGenerator[LiveCall]:
    playback = asyncio.Queue[bytes](maxsize=128)
    async with (
        voice_agent.websocket(
            session=session, on_audio=playback.put_nowait, on_event=observe_usage
        ) as stream,
        aclosing(_playback(playback)) as audio,
        asyncio.TaskGroup() as group,
    ):
        sender = group.create_task(_send_microphone(microphone, stream))
        try:
            yield LiveCall(stream, audio)
        finally:
            sender.cancel()


async def _send_microphone(
    microphone: MicrophoneTrack, stream: SocketVoiceStream
) -> None:
    async with aclosing(_receive(microphone)) as audio:
        async for pcm in audio:
            await stream.live.input_audio.append(pcm)


async def _playback(playback: asyncio.Queue[bytes]) -> AsyncGenerator[bytes]:
    while True:
        yield await playback.get()


@asynccontextmanager
async def _webrtc(
    voice_agent: VoiceAgent,
    microphone: MicrophoneTrack,
    session: Session | None,
    *,
    video: bool,
) -> AsyncGenerator[LiveCall]:
    configuration = RTCConfiguration(iceServers=[])
    peer = RTCPeerConnection(configuration)
    connected = asyncio.Event()

    @peer.on("connectionstatechange")
    def changed() -> None:
        if peer.connectionState in {"connected", "failed", "closed"}:
            connected.set()

    try:
        sender = peer.addTrack(microphone)
        camera = offer_video(peer) if video else None
        peer.createDataChannel("oai-events")
        offer = await peer.createOffer()
        await peer.setLocalDescription(offer)
        description = peer.localDescription
        if description is None:
            raise ConnectionError("WebRTC did not produce an offer")
        async with voice_agent.stream(
            description.sdp, session=session, on_event=observe_usage
        ) as stream:
            answer = RTCSessionDescription(sdp=stream.sdp_answer, type="answer")
            await peer.setRemoteDescription(answer)
            async with asyncio.timeout(_CONNECT_SECONDS):
                await connected.wait()
            if peer.connectionState != "connected":
                raise ConnectionError(
                    "Could not establish the GPT-Live media connection"
                )
            transceiver = next(t for t in peer.getTransceivers() if t.sender is sender)
            track = transceiver.receiver.track
            if track is None:
                raise ConnectionError("GPT-Live did not offer an audio track")
            async with (
                aclosing(_receive(track)) as audio,
                video_connection(stream, camera),
            ):
                yield LiveCall(stream, audio)
    finally:
        await peer.close()


async def _receive(track: MediaStreamTrack) -> AsyncGenerator[bytes]:
    resampler = av.AudioResampler(
        format="s16", layout="mono", rate=OUTPUT_FORMAT.sample_rate
    )
    while True:
        frame = await track.recv()
        if not isinstance(frame, av.AudioFrame):
            raise ConnectionError("Expected audio from GPT-Live")
        for mono in resampler.resample(frame):
            yield mono.to_ndarray().tobytes()
