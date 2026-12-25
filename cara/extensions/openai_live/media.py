import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, asynccontextmanager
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
from harnessed.integrations.openai_live import VoiceAgent, VoiceStream

from cara.audio import AudioFormat

INPUT_FORMAT = AudioFormat()
OUTPUT_FORMAT = AudioFormat(sample_rate=24_000)
_PACKET_SAMPLES = INPUT_FORMAT.sample_rate // 50
_PACKET_BYTES = _PACKET_SAMPLES * INPUT_FORMAT.sample_width
_TIME_BASE = Fraction(1, INPUT_FORMAT.sample_rate)
_CONNECT_SECONDS = 15.0


class MicrophoneTrack(AudioStreamTrack):
    def __init__(self) -> None:
        super().__init__()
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
        frame.planes[0].update(packet.ljust(_PACKET_BYTES, b"\0"))
        frame.sample_rate = INPUT_FORMAT.sample_rate
        frame.time_base = _TIME_BASE
        frame.pts = self._samples
        self._samples += _PACKET_SAMPLES
        return frame


@dataclass(frozen=True, slots=True)
class LiveCall:
    stream: VoiceStream
    audio: AsyncIterator[bytes]


@asynccontextmanager
async def connect(
    voice_agent: VoiceAgent, microphone: MicrophoneTrack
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
        peer.createDataChannel("oai-events")
        offer = await peer.createOffer()
        await peer.setLocalDescription(offer)
        description = peer.localDescription
        if description is None:
            raise ConnectionError("WebRTC did not produce an offer")
        async with voice_agent.stream(description.sdp) as stream:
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
            async with aclosing(_receive(track)) as audio:
                yield LiveCall(stream, audio)
    finally:
        microphone.stop()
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
