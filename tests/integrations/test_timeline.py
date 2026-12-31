from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from cara.integrations import Event
from cara.timeline import EventQuery, Timeline


async def test_batch_and_cursor_survive_replay_and_roll_back_together(tmp_path):
    path = tmp_path / "events.db"
    timeline = Timeline(path)
    event = Event(
        "42", "track.played", datetime(2026, 1, 1, tzinfo=UTC), {"track": "Home"}
    )
    await timeline.append("music", "history", [event, event], cursor="1")
    await timeline.append("music", "other", [event])
    await timeline.append("other", "history", [event], cursor="2")

    invalid = replace(
        event, id="44", occurred_at=event.occurred_at.replace(tzinfo=None)
    )
    with pytest.raises(ValueError, match="offset"):
        await timeline.append(
            "music", "history", [replace(event, id="43"), invalid], cursor="3"
        )

    restored = Timeline(path)
    assert await restored.cursor("music", "history") == "1"
    assert await restored.cursor("music", "other") is None
    assert await restored.cursor("other", "history") == "2"
    assert await restored.recent(EventQuery("music")) == [event]
    assert await restored.recent(EventQuery("other")) == [event]


async def test_queries_use_absolute_time_and_exclude_the_end(tmp_path):
    timeline = Timeline(tmp_path / "events.db")
    now = datetime.fromisoformat("2026-10-25T02:15:00+01:00")
    first = Event("1", "alarm.failed", now - timedelta(hours=1), {})
    last = Event("2", "alarm.failed", now, {})
    await timeline.append(
        "clock", "runs", [last, replace(last, id="3", type="ok"), first]
    )

    query = EventQuery("clock", "alarm.failed", since=first.occurred_at, until=now)
    assert await timeline.recent(query) == [first]
    assert await timeline.recent(EventQuery("clock", limit=1)) == [last]
