import asyncio
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from harnessed.testing import mount_plugin

from cara.extensions.memory import (
    Dreamer,
    Dreaming,
    DreamingSettings,
    MemoryChange,
    dreaming,
)

BERLIN = ZoneInfo("Europe/Berlin")


@pytest.fixture
def home_in_berlin(monkeypatch):
    monkeypatch.setattr(dreaming, "get_localzone", lambda: BERLIN)


@pytest.mark.usefixtures("home_in_berlin")
@pytest.mark.parametrize(
    "eve",
    [
        datetime(2026, 10, 24, 12, 0, tzinfo=BERLIN),
        datetime(2027, 3, 27, 12, 0, tzinfo=BERLIN),
    ],
    ids=["clocks go back", "clocks go forward"],
)
def test_a_clock_change_neither_shifts_nor_repeats_a_dream(tmp_path, monkeypatch, eve):
    now = eve.astimezone(UTC)
    yield_to_loop = asyncio.sleep

    class VirtualDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    async def sleep(seconds: float) -> None:
        nonlocal now
        now += timedelta(seconds=seconds)
        await yield_to_loop(0)

    monkeypatch.setattr(dreaming, "datetime", VirtualDatetime)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    dreamer = _NotesWhenItDreams(nights=3)
    settings = DreamingSettings(dreams_at=time(3))

    async def sleep_three_nights():
        async with mount_plugin(
            Dreaming(dreamer, settings, tmp_path / "dreaming.json")
        ):
            await dreamer.finished.wait()

    asyncio.run(sleep_three_nights())

    dreamed_at = [moment.astimezone(BERLIN) for moment in dreamer.dreamed_at]
    first_night = datetime.combine(eve, time(3), tzinfo=BERLIN) + timedelta(days=1)
    assert dreamed_at == [first_night + timedelta(days=night) for night in range(3)]


class _NotesWhenItDreams(Dreamer):
    def __init__(self, nights: int) -> None:
        self.dreamed_at: list[datetime] = []
        self.finished = asyncio.Event()
        self._nights = nights

    async def dream(self, since: datetime, until: datetime) -> list[MemoryChange]:
        self.dreamed_at.append(until)
        if len(self.dreamed_at) == self._nights:
            self.finished.set()
        return []
