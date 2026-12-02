import numpy as np
import pytest

from cara.extensions.camera.frames import Region, crop
from cara.extensions.camera.moments import MomentCollector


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


def _scene(rng: np.random.Generator) -> np.ndarray:
    # A still gray scene with the sensor noise of a webcam.
    noise = rng.normal(0, 4, size=(360, 640, 3))
    return np.clip(120 + noise, 0, 255).astype(np.uint8)


def test_still_scene_keeps_one_moment() -> None:
    rng = np.random.default_rng(0)
    collector = MomentCollector()

    for index in range(90):
        collector.offer(index / 30, _scene(rng))

    assert len(collector.moments(limit=6)) == 1


def test_brief_event_is_kept_between_still_scenes() -> None:
    rng = np.random.default_rng(0)
    collector = MomentCollector()

    for index in range(150):
        frame = _scene(rng)
        if 60 <= index < 66:
            frame[100:200, 300:400] = 255
        collector.offer(index / 30, frame)

    seconds = [moment.seconds for moment in collector.moments(limit=6)]
    assert any(2.0 <= second < 2.2 for second in seconds)


def test_continuous_motion_keeps_a_bounded_number_of_frames() -> None:
    rng = np.random.default_rng(0)
    collector = MomentCollector(max_candidates=8)

    for index in range(300):
        frame = _scene(rng)
        left = index * 2 % 600
        frame[:, left : left + 40] = 255
        collector.offer(index / 30, frame)

    assert len(collector.moments(limit=100)) <= 9


def test_exposure_change_of_the_whole_picture_is_no_moment() -> None:
    rng = np.random.default_rng(0)
    collector = MomentCollector()

    for index in range(60):
        # The camera darkens the picture by up to a third and recovers.
        gain = 1 - abs(index - 30) / 90
        frame = (_scene(rng) * gain).astype(np.uint8)
        collector.offer(index / 30, frame)

    assert len(collector.moments(limit=6)) == 1
