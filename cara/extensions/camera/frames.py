import base64

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict

type Frame = np.ndarray

# Below this many pixels per side a crop shows no more than the full photo.
_MIN_CROP_PIXELS = 32
_JPEG_QUALITY = 90


class Region(BaseModel):
    """A rectangle as fractions of a photo's width and height, from the top left."""

    model_config = ConfigDict(
        frozen=True,
        json_schema_extra={
            "description": (
                "A rectangle as fractions of a photo's width and height, "
                "from the top left."
            )
        },
    )

    left: float
    top: float
    width: float
    height: float


def crop(frame: Frame, region: Region) -> Frame:
    """Cut ``region`` out of ``frame`` at full resolution."""
    if region.left + region.width > 1 or region.top + region.height > 1:
        raise ValueError("The region must lie inside the photo")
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
    """Shrink ``frame`` so its longer side has at most ``max_side`` pixels."""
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
        raise RuntimeError("Could not encode the photo as JPEG")
    return buffer.tobytes()


def decode_jpeg(jpeg: bytes) -> Frame:
    buffer = np.frombuffer(jpeg, dtype=np.uint8)
    frame = cv2.imdecode(buffer, cv2.IMREAD_COLOR)
    if frame is None:
        raise ValueError("Could not decode the photo as JPEG")
    return frame
