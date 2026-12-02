import asyncio
from typing import Annotated

from harnessed import Plugin, PluginScope, ToolError, tool
from harnessed.models import ImageDetail, ImagePart, TextPart, ToolResult
from pydantic import Field

from cara.extensions.camera.frames import Frame, Region, crop, fit, jpeg_data_url
from cara.extensions.camera.settings import CameraSettings
from cara.extensions.camera.webcam import CameraUnavailableError, Webcam

# Enough for an overview while keeping each photo near a thousand tokens.
_PHOTO_MAX_SIDE = 1280
_ZOOM_MAX_SIDE = 1536

type Fraction = Annotated[float, Field(ge=0, le=1)]
type Extent = Annotated[float, Field(gt=0, le=1)]


class Camera(Plugin):
    """Let Cara take a photo with the device camera and look closer at parts of it."""

    def __init__(self, settings: CameraSettings | None = None) -> None:
        super().__init__()
        if settings is None:
            settings = CameraSettings()
        self._webcam = Webcam(settings)
        self._photo: Frame | None = None

    async def setup(self, scope: PluginScope) -> None:
        self._photo = None

    @tool(readonly=True)
    async def take_photo(self) -> ToolResult:
        """Take a photo with the device camera and look at it.

        Use it when the user asks what you see, shows you something or wants
        you to read or identify something in front of the camera. Never take
        a photo the user did not ask for. To read small text or details, take
        one photo and then use zoom_photo instead of taking another.
        """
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

    @tool(readonly=True)
    async def zoom_photo(
        self, left: Fraction, top: Fraction, width: Extent, height: Extent
    ) -> ToolResult:
        """Look at a region of the last photo at full resolution.

        Give the region as fractions of the photo from its top left corner:
        left=0.5, top=0, width=0.5, height=0.5 is the top right quarter.
        """
        if self._photo is None:
            raise ToolError("Take a photo with take_photo first")
        region = Region(left=left, top=top, width=width, height=height)
        try:
            detail = crop(self._photo, region)
        except ValueError as error:
            raise ToolError(str(error)) from error
        detail_height, detail_width = detail.shape[:2]
        description = TextPart(
            f"Region of {detail_width}x{detail_height} pixels from the last photo."
        )
        enlargement = fit(detail, _ZOOM_MAX_SIDE)
        enlargement_url = jpeg_data_url(enlargement)
        image = ImagePart(enlargement_url, ImageDetail.HIGH)
        return ToolResult((description, image))
