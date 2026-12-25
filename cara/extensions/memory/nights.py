from datetime import datetime, time, timedelta


def next_dream_at(
    dreams_at: time,
    dreamed_until: datetime | None,
    last_attempt: datetime | None,
    *,
    now: datetime,
) -> datetime:
    previous = max(
        (moment for moment in (dreamed_until, last_attempt) if moment is not None),
        default=now,
    )
    local = previous.astimezone(now.tzinfo)
    due_at = datetime.combine(local.date(), dreams_at, tzinfo=now.tzinfo)
    if due_at <= local:
        due_at += timedelta(days=1)
    return due_at
