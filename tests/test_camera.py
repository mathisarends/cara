import numpy as np
import pytest

from cara.extensions.camera.frames import Region, crop


def _photo() -> np.ndarray:
    # Each pixel stores its own column and row, so a crop reveals its origin.
    rows, columns = np.indices((1080, 1920))
    return np.stack([columns, rows, np.zeros_like(rows)], axis=-1)


def test_crop_maps_fractions_to_full_resolution_pixels() -> None:
    region = Region(left=0.5, top=0.25, width=0.25, height=0.5)

    detail = crop(_photo(), region)

    assert detail.shape[:2] == (540, 480)
    assert tuple(detail[0, 0, :2]) == (960, 270)


def test_crop_rejects_region_beyond_photo_edge() -> None:
    region = Region(left=0.8, top=0, width=0.4, height=0.5)

    with pytest.raises(ValueError, match="inside the photo"):
        crop(_photo(), region)


def test_crop_rejects_region_too_small_to_show_more() -> None:
    region = Region(left=0.5, top=0.5, width=0.01, height=0.01)

    with pytest.raises(ValueError, match="at least"):
        crop(_photo(), region)
