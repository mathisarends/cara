import asyncio
from typing import Annotated, Self

from harnessed import Plugin, PluginScope, ToolError, tool
from harnessed.models import ImageDetail, ImagePart, TextPart, ToolResult
from pydantic import Field

from .frames import Frame, Region, crop, fit, jpeg_data_url
from .moments import Moment
from .recorder import (
    NoRecordingError,
    Recorder,
    Recording,
    RecordingActiveError,
)
from .settings import CameraSettings
from .sheets import contact_sheet
from .webcam import CameraUnavailableError, Webcam

# Enough for an overview while keeping each photo near a thousand tokens.
_PHOTO_MAX_SIDE = 1280
_ZOOM_MAX_SIDE = 1536

type Fraction = Annotated[float, Field(ge=0, le=1)]
type Extent = Annotated[float, Field(gt=0, le=1)]


class CameraRecording(Plugin):
    """Own the camera and its recorder for as long as Cara runs.

    A recording outlives the session that started it, so Cara can watch beyond
    the end of a voice conversation. The camera turns off when Cara stops while
    a recording still runs.
    """

    def __init__(self, webcam: Webcam, recorder: Recorder) -> None:
        super().__init__()
        self._webcam = webcam
        self._recorder = recorder

    @classmethod
    def create(cls, settings: CameraSettings) -> Self:
        webcam = Webcam(settings)
        recorder = Recorder(webcam, settings.max_recording_seconds)
        return cls(webcam, recorder)

    def tools(self) -> "Camera":
        return Camera(self._webcam, self._recorder)

    async def setup(self, scope: PluginScope) -> None:
        scope.effect(lambda: asyncio.to_thread(self._recorder.close))


class Camera(Plugin):
    """Keep photos and zoom targets local to a session on the shared camera."""

    def __init__(self, webcam: Webcam, recorder: Recorder) -> None:
        super().__init__()
        self._webcam = webcam
        self._recorder = recorder
        self._photo: Frame | None = None
        self._moments: tuple[Moment, ...] = ()

    @tool(
        description=(
            "Take a photo with the device camera and look at it.\n\n"
            "Use it when the user asks what you see, shows you something or wants "
            "you to read or identify something in front of the camera. Never take "
            "a photo the user did not ask for. To read small text or details, take "
            "one photo and then use zoom_photo instead of taking another."
        )
    )
    async def take_photo(self) -> ToolResult:
        photo = self._recorder.last_frame()
        if photo is None:
            try:
                photo = await asyncio.to_thread(self._webcam.capture)
            except CameraUnavailableError as error:
                raise ToolError(str(error)) from error
        self._photo = photo
        height, width = photo.shape[:2]
        overview = fit(photo, _PHOTO_MAX_SIDE)
        description = TextPart(
            f"Photo taken at {width}x{height} pixels. zoom_photo shows a region "
            "of it at full resolution."
        )
        overview_url = jpeg_data_url(overview)
        image = ImagePart(overview_url)
        return ToolResult((description, image))

    @tool(
        description=(
            "Start recording with the device camera to watch something happen.\n\n"
            "Use it when the user wants you to watch them do or show something "
            "that changes over time, such as how they assemble or use a thing. The "
            "recording runs in the background, also after this turn and while the "
            "user speaks, until you call stop_recording. Call stop_recording as "
            "soon as the user is done or asks what you saw. While it runs, answer "
            "what the user says while showing you in a few words."
        )
    )
    async def start_recording(self) -> str:
        try:
            await asyncio.to_thread(self._recorder.start)
        except (CameraUnavailableError, RecordingActiveError) as error:
            raise ToolError(str(error)) from error
        limit = self._recorder.max_seconds
        return f"Recording. It stops by itself after {limit:.0f} s."

    @tool(
        description="Stop the recording and look at the moments in which the view changed."
    )
    async def stop_recording(self) -> ToolResult:
        try:
            recording = await asyncio.to_thread(self._recorder.stop)
        except NoRecordingError as error:
            raise ToolError(
                "No recording is running; start_recording starts one"
            ) from error
        if not recording.moments:
            raise ToolError(recording.failure or "The recording kept no picture")
        self._moments = recording.moments
        moments = list(recording.moments)
        sheet = await asyncio.to_thread(contact_sheet, moments)
        sheet_url = jpeg_data_url(sheet)
        description = TextPart(_describe(recording))
        image = ImagePart(sheet_url, ImageDetail.HIGH)
        return ToolResult((description, image))

    @tool(
        description=(
            "Look at a region of the last photo, or of a recorded moment, at full "
            "resolution.\n\n"
            "Give the region as fractions of the picture from its top left corner: "
            "left=0.5, top=0, width=0.5, height=0.5 is the top right quarter. Give "
            "moment, its number on the last recording's overview, to zoom into "
            "that moment instead of the last photo."
        ),
        readonly=True,
    )
    async def zoom_photo(
        self,
        left: Fraction,
        top: Fraction,
        width: Extent,
        height: Extent,
        moment: Annotated[int, Field(ge=1)] | None = None,
    ) -> ToolResult:
        picture = self._picture(moment)
        region = Region(left=left, top=top, width=width, height=height)
        try:
            detail = crop(picture, region)
        except ValueError as error:
            raise ToolError(str(error)) from error
        detail_height, detail_width = detail.shape[:2]
        description = TextPart(
            f"Region of {detail_width}x{detail_height} pixels at full resolution."
        )
        enlargement = fit(detail, _ZOOM_MAX_SIDE)
        enlargement_url = jpeg_data_url(enlargement)
        image = ImagePart(enlargement_url, ImageDetail.HIGH)
        return ToolResult((description, image))

    def _picture(self, moment: int | None) -> Frame:
        if moment is None:
            if self._photo is None:
                raise ToolError("Take a photo with take_photo first")
            return self._photo
        if not self._moments:
            raise ToolError("No recording to zoom into; stop_recording ends one")
        if moment > len(self._moments):
            raise ToolError(f"The last recording has moments 1 to {len(self._moments)}")
        return self._moments[moment - 1].frame()


def _describe(recording: Recording) -> str:
    times = ", ".join(
        f"{number} at {moment.seconds:.1f} s"
        for number, moment in enumerate(recording.moments, start=1)
    )
    lines = [f"Recorded {recording.seconds:.1f} s, {recording.frame_count} frames."]
    if len(recording.moments) == 1:
        lines.append("Nothing visibly changed; the image shows the view.")
    else:
        lines.append(
            f"The image shows the {len(recording.moments)} moments that differ "
            f"most, numbered: {times}."
        )
    if recording.reached_limit:
        lines.append("The recording stopped by itself at its time limit.")
    if recording.failure is not None:
        lines.append(f"The recording ended early: {recording.failure}.")
    lines.append("zoom_photo with moment shows one of them at full resolution.")
    return " ".join(lines)
