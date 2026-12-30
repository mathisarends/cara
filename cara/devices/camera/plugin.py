from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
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

_ZOOM_MAX_SIDE = 1536


class CameraRecording(Plugin):
    def __init__(self, webcam: Webcam, recorder: Recorder) -> None:
        super().__init__()
        self._webcam = webcam
        self._recorder = recorder

    @classmethod
    def create(cls, settings: CameraSettings) -> Self:
        webcam = Webcam(settings)
        recorder = Recorder(webcam, settings.max_recording_seconds)
        return cls(webcam, recorder)

    def tools(self) -> Camera:
        return Camera(self._recorder)

    def live_frames(self) -> AsyncGenerator[Frame]:
        return self._webcam.live_frames()

    async def setup(self, scope: PluginScope) -> None:
        scope.effect(lambda: asyncio.to_thread(self._recorder.close))


class Camera(Plugin):
    def __init__(self, recorder: Recorder) -> None:
        super().__init__()
        self._recorder = recorder
        self._moments: tuple[Moment, ...] = ()

    @tool(
        description=(
            "Start recording with the device camera to watch something happen.\n\n"
            "Use it when the user wants you to watch them do or show something "
            "that changes over time, such as how they assemble or use a thing. The "
            "recording runs in the background, also after this turn and while the "
            "user speaks, until you call stop_recording. Call stop_recording as "
            "soon as the user is done or asks what you saw. While it runs, answer "
            "what the user says while showing you in a few words. If "
            "start_live_video is available, record only when the user asks "
            "for a recording."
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
        description="Stop the recording and look at the moments in which the "
        "view changed."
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
            "Look at a region of a recorded moment at full resolution. Give moment, "
            "its number on the last recording's overview."
        ),
        readonly=True,
    )
    async def zoom_moment(
        self, moment: Annotated[int, Field(ge=1)], region: Region
    ) -> ToolResult:
        if not self._moments:
            raise ToolError("No recording to zoom into; stop_recording ends one")
        if moment > len(self._moments):
            raise ToolError(f"The last recording has moments 1 to {len(self._moments)}")
        picture = self._moments[moment - 1].frame()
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
    lines.append("zoom_moment shows one of them at full resolution.")
    return " ".join(lines)
