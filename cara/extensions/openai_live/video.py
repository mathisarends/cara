import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from aiortc import MediaStreamError, RTCPeerConnection, RTCRtpSender, RTCRtpTransceiver
from harnessed import Plugin, Session, ToolError, tool
from harnessed.errors import ProviderError, SessionClosed
from harnessed.integrations.openai_live import LiveControl, VoiceStream

from cara.agent import LiveThread

from .track import CameraTrack, VideoSource

logger = logging.getLogger(__name__)

_START_TIMEOUT_SECONDS = 12.0
_STOP_TIMEOUT_SECONDS = 2.0
_UPDATE_TIMEOUT_SECONDS = 2.0
_SHARING = (
    "Camera sharing has started. Use fresh video frames to answer questions about "
    "the current view. If no frames have arrived, say so. Do not announce this update."
)
_STOPPED = (
    "The camera is off. Earlier frames are historical. You no longer have a live "
    "view. Do not announce this update."
)


class VideoSessions:
    def __init__(self, live_thread: LiveThread, video_source: VideoSource) -> None:
        self._live_thread = live_thread
        self._video_source = video_source

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[Session]:
        tools = LiveVideo(self._video_source)
        async with self._live_thread.session() as session, session.mount(tools):
            yield session


class LiveVideo(Plugin):
    def __init__(self, video_source: VideoSource) -> None:
        super().__init__()
        self._video_source = video_source
        self._sender: RTCRtpSender | None = None
        self._live: LiveControl | None = None
        self._track: CameraTrack | None = None
        self._monitor: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def connected(
        self, transceiver: RTCRtpTransceiver, live: LiveControl
    ) -> AsyncGenerator[None]:
        if transceiver.currentDirection in {"sendonly", "sendrecv"}:
            self._sender = transceiver.sender
            self._live = live
        try:
            yield
        finally:
            self._live = None
            if self._track is not None:
                self._track.stop()
            async with self._lock:
                await self._stop()
                self._sender = None

    @tool(
        description=(
            "Start sharing the device camera with GPT-Live for this call only. "
            "Use only when the user explicitly asks to turn on or share live video. "
            "Never start sharing for a photo, recording or unrelated request. "
            "The voice model sees the video. Do not invent visual details."
        )
    )
    async def start_live_video(self) -> str:
        async with self._lock:
            sender = self._sender
            if sender is None or self._live is None:
                raise ToolError("This call did not negotiate video. Audio is still on.")
            if self._track is not None:
                return "Live camera sharing is already on."
            track = CameraTrack(self._video_source)
            self._track = track
            try:
                async with asyncio.timeout(_START_TIMEOUT_SECONDS):
                    await track.ready()
                sender.replaceTrack(track)
                self._monitor = asyncio.create_task(self._watch(track))
                await self._notify(_SHARING)
            except (MediaStreamError, TimeoutError) as error:
                await self._stop()
                raise ToolError(
                    "Could not start the camera. Check the device or its availability."
                ) from error
            except BaseException:
                await self._stop()
                raise
            return "Live camera sharing is on until stopped or the call ends."

    @tool(
        description=(
            "Stop sharing live video immediately and release the camera. "
            "Use whenever the user asks to turn off the camera or stop sharing. "
            "The voice conversation continues."
        )
    )
    async def stop_live_video(self) -> str:
        async with self._lock:
            if self._track is None:
                return "Live camera sharing is already off."
            await self._stop()
            await self._notify(_STOPPED)
            return "Live camera sharing is off."

    async def _stop(self) -> None:
        track, self._track = self._track, None
        if track is not None:
            if self._sender is not None:
                self._sender.replaceTrack(None)
            track.stop()
        monitor, self._monitor = self._monitor, None
        try:
            async with asyncio.timeout(_STOP_TIMEOUT_SECONDS):
                if monitor is not None:
                    await asyncio.shield(monitor)
                elif track is not None:
                    await track.finished()
        except TimeoutError:
            logger.warning("Video detached. Still waiting for the camera to close.")

    async def _watch(self, track: CameraTrack) -> None:
        await track.finished()
        if self._track is track:
            self._track = None
            if self._sender is not None:
                self._sender.replaceTrack(None)
            await self._notify(_STOPPED)

    async def _notify(self, instructions: str) -> None:
        live = self._live
        if live is None:
            return
        try:
            async with asyncio.timeout(_UPDATE_TIMEOUT_SECONDS):
                await live.instructions.append(instructions)
        except (SessionClosed, ProviderError, TimeoutError):
            logger.warning("Could not update GPT-Live about camera sharing")


def offer_video(peer: RTCPeerConnection) -> RTCRtpTransceiver:
    transceiver = peer.addTransceiver("video", direction="sendonly")
    codecs = RTCRtpSender.getCapabilities("video").codecs
    h264 = [codec for codec in codecs if codec.mimeType == "video/H264"]
    transceiver.setCodecPreferences(h264)
    return transceiver


@asynccontextmanager
async def video_connection(
    stream: VoiceStream, transceiver: RTCRtpTransceiver | None
) -> AsyncGenerator[None]:
    if transceiver is None:
        yield
        return
    video = stream.session.plugin(LiveVideo)
    async with video.connected(transceiver, stream.live):
        yield
