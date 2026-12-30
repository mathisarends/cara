import base64
from typing import Annotated

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field

type Frame = np.ndarray
type _Offset = Annotated[float, Field(ge=0, le=1)]
type _Extent = Annotated[float, Field(gt=0, le=1)]

_MIN_CROP_PIXELS = 32
_JPEG_QUALITY = 90


class Region(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        json_schema_extra={
            "description": (
                "A rectangle as fractions of a picture's width and height, from "
                "its top left corner: left=0.5, top=0, width=0.5, height=0.5 is "
                "the top right quarter."
            )
        },
    )

    left: _Offset
    top: _Offset
    width: _Extent
    height: _Extent


def crop(frame: Frame, region: Region) -> Frame:
    if region.left + region.width > 1 or region.top + region.height > 1:
        raise ValueError("The region must lie inside the picture")
    frame_height, frame_width = frame.shape[:2]
    left = round(region.left * frame_width)
    top = round(region.top * frame_height)
    right = round((region.left + region.width) * frame_width)
    bottom = round((region.top + region.height) * frame_height)
    if right - left < _MIN_CROP_PIXELS or bottom - top < _MIN_CROP_PIXELS:
        raise ValueError(
            f"The region spans {right - left}x{bottom - top} pixels; "
            f"choose at least {_MIN_CROP_PIXELS}x{_MIN_CROP_PIXELS}"
        )
    return frame[top:bottom, left:right]


def fit(frame: Frame, max_side: int) -> Frame:
    frame_height, frame_width = frame.shape[:2]
    scale = max_side / max(frame_width, frame_height)
    if scale >= 1:
        return frame
    size = (round(frame_width * scale), round(frame_height * scale))
    return cv2.resize(frame, size, interpolation=cv2.INTER_AREA)


def jpeg_data_url(frame: Frame) -> str:
    jpeg = encode_jpeg(frame)
    data = base64.b64encode(jpeg).decode("ascii")
    return f"data:image/jpeg;base64,{data}"


def encode_jpeg(frame: Frame) -> bytes:
    encoded, buffer = cv2.imencode(
        ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, _JPEG_QUALITY]
    )
    if not encoded:
        raise RuntimeError("Could not encode the picture as JPEG")
    return buffer.tobytes()


def decode_jpeg(jpeg: bytes) -> Frame:
    buffer = np.frombuffer(jpeg, dtype=np.uint8)
    frame = cv2.imdecode(buffer, cv2.IMREAD_COLOR)
    if frame is None:
        raise ValueError("Could not decode the picture as JPEG")
    return frame
