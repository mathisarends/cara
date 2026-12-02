import math

import cv2
import numpy as np

from cara.extensions.camera.frames import Frame
from cara.extensions.camera.moments import Moment

_SHEET_WIDTH = 1536
_GAP = 8
_LABEL_HEIGHT = 30
_BACKGROUND = (17, 17, 17)
_LABEL_COLOR = (255, 255, 255)
_FONT = cv2.FONT_HERSHEY_SIMPLEX


def contact_sheet(moments: list[Moment]) -> Frame:
    """The moments in reading order on one dark image, each under its number and time."""
    columns = math.ceil(math.sqrt(len(moments)))
    rows = math.ceil(len(moments) / columns)
    tile_width = (_SHEET_WIDTH - _GAP * (columns + 1)) // columns
    tiles = [_tile(moment.frame(), tile_width) for moment in moments]
    tile_height = max(tile.shape[0] for tile in tiles)
    cell_height = _LABEL_HEIGHT + tile_height
    height = _GAP + rows * (cell_height + _GAP)
    sheet = np.full((height, _SHEET_WIDTH, 3), _BACKGROUND, dtype=np.uint8)
    for index, (moment, tile) in enumerate(zip(moments, tiles, strict=True)):
        left = _GAP + (index % columns) * (tile_width + _GAP)
        top = _GAP + (index // columns) * (cell_height + _GAP)
        label = f"{index + 1}: {moment.seconds:.1f} s"
        baseline = (left + 2, top + _LABEL_HEIGHT - 8)
        cv2.putText(sheet, label, baseline, _FONT, 0.7, _LABEL_COLOR, 2, cv2.LINE_AA)
        tile_top = top + _LABEL_HEIGHT
        sheet[tile_top : tile_top + tile.shape[0], left : left + tile.shape[1]] = tile
    return sheet


def _tile(frame: Frame, width: int) -> Frame:
    frame_height, frame_width = frame.shape[:2]
    height = round(frame_height * width / frame_width)
    return cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)
