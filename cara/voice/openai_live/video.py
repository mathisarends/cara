import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from aiortc import MediaStreamError, RTCPeerConnection, RTCRtpSender, RTCRtpTransceiver
from harnessed import Plugin, Session, ToolError, tool
from harnessed.errors import ProviderError, SessionClosed
from harnessed.openai_live import LiveControl, VoiceStream

from cara.agent import Conversation
from cara.devices import LiveCameras
from cara.situation import VOICE_ORIGIN

from .track import CameraFeed, CameraTrack

logger = logging.getLogger(__name__)

_START_TIMEOUT_SECONDS = 12.0
_STOP_TIMEOUT_SECONDS = 2.0
_UPDATE_TIMEOUT_SECONDS = 2.0
_SHARING = (
    "Camera sharing has started. Answer the user's open question about the view "
    "from fresh video frames. If no frames have arrived, say so. Do not announce "
    "this update."
)
_STOPPED = (
    "The camera is off. Earlier frames are historical. You no longer have a live "
    "view. Do not announce this update."
)


class VideoSessions:
    def __init__(self, conversation: Conversation, cameras: LiveCameras) -> None:
        self._conversation = conversation
        self._cameras = cameras

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[Session]:
        tools = LiveVideo(self._cameras)
        async with self._conversation.session() as session, session.mount(tools):
            yield session


class LiveVideo(Plugin):
    def __init__(self, cameras: LiveCameras) -> None:
        super().__init__()
        self._cameras = cameras
        self._sender: RTCRtpSender | None = None
        self._live: LiveControl | None = None
        self._track = CameraTrack()
        self._feed: CameraFeed | None = None
        self._opening: CameraFeed | None = None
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
            self._cancel_opening()
            self._track.stop()
            async with self._lock:
                await self._stop()
                self._sender = None

    @tool(
        description=(
            "List camera source IDs, descriptions and the current view without "
            "opening any camera. A listed camera may be busy or unplugged."
        ),
        readonly=True,
    )
    async def list_cameras(self) -> str:
        cameras = self._cameras.available()
        active = self._feed.source if self._feed is not None else None
        views = {name: camera.description for name, camera in cameras.items()}
        return json.dumps({"cameras": views, "active": active}, ensure_ascii=False)

    @tool(
        description=(
            "Let the voice see live video from a camera during this call.\n\n"
            "Start it as soon as the user asks you to look, shows or holds something "
            "up, or asks what you see. That request is the permission. Never start "
            "it because a view might merely help. Omit source for the camera in the "
            "room where the user is speaking. Otherwise use a source ID from "
            "list_cameras and ask if ambiguous. Never substitute another camera."
        )
    )
    async def start_live_video(self, source: str | None = None) -> str:
        async with self._lock:
            if self._feed is not None:
                if source is None or self._feed.source == source:
                    return f"Already sharing {self._feed.source}."
                raise ToolError(
                    "Already sharing. Use switch_live_video to change cameras."
                )
            return await self._share(source)

    @tool(
        description=(
            "Switch an active live view to another camera for this call. Use only "
            "when the user requests a change of view. Select a source ID from "
            "list_cameras and ask if ambiguous."
        )
    )
    async def switch_live_video(self, source: str) -> str:
        async with self._lock:
            if self._feed is None:
                raise ToolError("Live video is off. Start sharing first.")
            if self._feed.source == source:
                return f"Already sharing {source}."
            return await self._share(source)

    @tool(
        description=(
            "Stop sharing live video immediately and release the camera. Use it "
            "when the user asks to stop and once they have moved on from what they "
            "were showing. The voice conversation continues."
        )
    )
    async def stop_live_video(self) -> str:
        self._cancel_opening()
        async with self._lock:
            if self._feed is None:
                return "Live camera sharing is already off."
            await self._stop()
            await self._notify(_STOPPED)
            return "Live camera sharing is off."

    async def _share(self, source: str | None) -> str:
        sender = self._sender
        if sender is None or self._live is None:
            raise ToolError("This call did not negotiate video. Audio is still on.")
        feed = self._open(source)
        source = feed.source
        self._opening = feed
        try:
            async with asyncio.timeout(_START_TIMEOUT_SECONDS):
                await feed.ready()
            if sender.track is None:
                sender.replaceTrack(self._track)
            self._track.select(feed)
        except (MediaStreamError, TimeoutError) as error:
            await _release(feed, None)
            status = f" Still sharing {self._feed.source}." if self._feed else ""
            raise ToolError(f"Could not start the camera {source}.{status}") from error
        except BaseException:
            await _release(feed, None)
            raise
        finally:
            self._opening = None
        previous = self._feed
        monitor = self._monitor
        self._feed = feed
        self._monitor = asyncio.create_task(self._watch(feed))
        if previous is not None:
            await _release(previous, monitor)
        if self._feed is not feed:
            raise ToolError(f"Camera {source} stopped. Live sharing is off.")
        await self._notify(
            f"{_SHARING} Current camera: {source}. Earlier views are historical."
        )
        return (
            f"Sharing {source} until stopped or the call ends. The voice sees it and "
            "answers questions about the view itself. Confirm only that it can look."
        )

    def _open(self, source: str | None) -> CameraFeed:
        cameras = self._cameras.available()
        if not cameras:
            raise ToolError("No cameras available. Check the camera nodes.")
        if source is None:
            origin = VOICE_ORIGIN.get()
            room_id = origin.room_id if origin is not None else None
            source = self._cameras.preferred(room_id, cameras.keys())
            if source is None:
                raise ToolError("No unambiguous default. Ask which camera to use.")
        if source not in cameras:
            raise ToolError(f"Camera {source!r} is unavailable. Use list_cameras.")
        return CameraFeed(source, cameras[source])

    def _cancel_opening(self) -> None:
        if self._opening is not None:
            self._opening.stop()

    async def _stop(self) -> None:
        feed, self._feed = self._feed, None
        monitor, self._monitor = self._monitor, None
        if feed is not None:
            self._track.select(None)
            if self._sender is not None:
                self._sender.replaceTrack(None)
            await _release(feed, monitor)

    async def _watch(self, feed: CameraFeed) -> None:
        await feed.finished()
        if self._feed is feed:
            self._feed = None
            self._track.select(None)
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


async def _release(feed: CameraFeed, monitor: asyncio.Task[None] | None) -> None:
    feed.stop()
    try:
        async with asyncio.timeout(_STOP_TIMEOUT_SECONDS):
            if monitor is None:
                await feed.finished()
            else:
                await asyncio.shield(monitor)
    except TimeoutError:
        logger.warning("Video detached. Still waiting for the camera to close.")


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
