from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from croniter import croniter
from pydantic import BaseModel, Field
from tzlocal import get_localzone_name

from cara.agent import IsolatedTurns

from .models import HeartbeatStatus, Notice, RunHistory

logger = logging.getLogger(__name__)

_CLOCK_CHANGE_CHECK_SECONDS = 60.0
_FIRST_LOOKBACK = timedelta(days=1)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_STRUCTURE_LINE = re.compile(r"#.*|[-*+]\s*(\[\s?\])?")


class Heartbeat:
    def __init__(
        self,
        run_history: RunHistory,
        schedule: str,
        checklist_path: Path,
        state_path: Path,
    ) -> None:
        if not croniter.is_valid(schedule):
            raise ValueError(f"{schedule!r} is not a valid cron expression")
        self._run_history = run_history
        self._schedule = schedule
        self._timezone = get_localzone_name()
        self._checklist_path = checklist_path
        self._state_path = state_path
        self._state: _State | None = None

    async def run(self, isolated_turns: IsolatedTurns) -> None:
        last_attempt: datetime | None = None
        while True:
            due_at = self._due_at(last_attempt)
            await _sleep_until(due_at)
            now = _now()
            last_attempt = now
            paused_until = self._current_state().paused_until
            if paused_until is not None and now < paused_until:
                logger.info(
                    "Skipping the heartbeat check, paused until %s", paused_until
                )
                continue
            try:
                await self._check(isolated_turns, now)
            except Exception:
                logger.exception("The heartbeat check failed")

    def pause(self, until: datetime) -> HeartbeatStatus:
        state = replace(self._current_state(), paused_until=until)
        self._save(state)
        return self.status()

    def resume(self) -> HeartbeatStatus:
        state = replace(self._current_state(), paused_until=None)
        self._save(state)
        return self.status()

    def status(self) -> HeartbeatStatus:
        state = self._current_state()
        now = _now()
        paused_until = state.paused_until
        if paused_until is not None and paused_until <= now:
            paused_until = None
        after = now if paused_until is None else paused_until
        next_check_at = self._next_occurrence(after)
        return HeartbeatStatus(
            schedule=self._schedule,
            timezone=self._timezone,
            last_check_at=state.checked_at,
            next_check_at=next_check_at,
            paused_until=paused_until,
        )

    def take_notices(self) -> list[Notice]:
        notices = list(self._current_state().notices)
        if notices:
            state = replace(self._current_state(), notices=())
            self._save(state)
        return notices

    async def _check(self, isolated_turns: IsolatedTurns, now: datetime) -> None:
        checked_at = self._current_state().checked_at
        since = now - _FIRST_LOOKBACK if checked_at is None else checked_at
        checklist = await asyncio.to_thread(_read_checklist, self._checklist_path)
        problems = await self._run_history.describe_unsuccessful_runs(since)
        if _has_entries(checklist) or problems:
            pending = self._current_state().notices
            prompt = _check_prompt(now, checklist, problems, pending=pending)
            report = await isolated_turns.answer(prompt, _CheckReport)
            notice = (report.notice or "").strip()
            if notice:
                self._add_notice(notice, now)
                logger.info("The heartbeat check left a notice for the user")
        else:
            logger.debug("Skipping the heartbeat check: nothing to check")
        state = replace(self._current_state(), checked_at=now)
        self._save(state)

    def _add_notice(self, text: str, created_at: datetime) -> None:
        state = self._current_state()
        if any(notice.text == text for notice in state.notices):
            return
        notice = Notice(text, created_at)
        state = replace(state, notices=(*state.notices, notice))
        self._save(state)

    def _due_at(self, last_attempt: datetime | None) -> datetime:
        checked_at = self._current_state().checked_at
        moments = [
            moment for moment in (checked_at, last_attempt) if moment is not None
        ]
        if not moments:
            return _now()
        return self._next_occurrence(max(moments))

    def _next_occurrence(self, after: datetime) -> datetime:
        zone = ZoneInfo(self._timezone)
        occurrence = croniter(self._schedule, after.astimezone(zone)).get_next(datetime)
        return occurrence.astimezone()

    def _current_state(self) -> _State:
        if self._state is None:
            self._state = _read_state(self._state_path)
        return self._state

    def _save(self, state: _State) -> None:
        self._state = state
        _write_state(self._state_path, state)


@dataclass(frozen=True, slots=True)
class _State:
    checked_at: datetime | None = None
    paused_until: datetime | None = None
    notices: tuple[Notice, ...] = ()


class _CheckReport(BaseModel):
    notice: str | None = Field(
        default=None,
        description=(
            "What the user should hear the next time they talk to you, in one "
            "or two short spoken sentences. Null when nothing is new for them."
        ),
    )


async def _sleep_until(due_at: datetime) -> None:
    while (remaining := (due_at - _now()).total_seconds()) > 0:  # noqa: ASYNC110 -- short sleeps notice a changed wall clock
        await asyncio.sleep(min(remaining, _CLOCK_CHANGE_CHECK_SECONDS))


def _read_checklist(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _check_prompt(
    now: datetime,
    checklist: str,
    problems: list[str],
    *,
    pending: tuple[Notice, ...],
) -> str:
    introduction = (
        f"[Heartbeat] It is {now:%H:%M on %A, %Y-%m-%d}. This is your scheduled "
        "check. Nobody is listening, you cannot ask questions, and nothing you "
        "write is spoken now."
    )
    sections = [introduction]
    if _has_entries(checklist):
        sections.append(
            "Your checklist from HEARTBEAT.md:\n"
            f"<checklist>\n{checklist.strip()}\n</checklist>\n"
            "Work through each entry with your tools. Edit HEARTBEAT.md to remove "
            "entries that are done or past their end, and keep the others as they are."
        )
    if problems:
        listed = "\n".join(problems)
        sections.append(
            "These automation runs since your last check did not do what was "
            f"asked:\n{listed}\nDecide whether the user needs to know."
        )
    if pending:
        listed = "\n".join(f"- {notice.text}" for notice in pending)
        sections.append(
            f"The user has not heard these notices yet; do not repeat them:\n{listed}"
        )
    sections.append(
        "Give a notice only for what the user should hear the next time they "
        "talk to you. Leave it empty when nothing is new for them."
    )
    return "\n\n".join(sections)


def _has_entries(checklist: str) -> bool:
    text = _COMMENT.sub("", checklist)
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not _STRUCTURE_LINE.fullmatch(stripped):
            return True
    return False


def _read_state(path: Path) -> _State:
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _State()
    data = json.loads(content)
    notices = tuple(
        Notice(entry["text"], datetime.fromisoformat(entry["created_at"]))
        for entry in data.get("notices", [])
    )
    return _State(
        checked_at=_parse_moment(data.get("checked_at")),
        paused_until=_parse_moment(data.get("paused_until")),
        notices=notices,
    )


def _write_state(path: Path, state: _State) -> None:
    data = {
        "checked_at": _format_moment(state.checked_at),
        "paused_until": _format_moment(state.paused_until),
        "notices": [
            {"text": notice.text, "created_at": notice.created_at.isoformat()}
            for notice in state.notices
        ],
    }
    content = json.dumps(data)
    path.write_text(content, encoding="utf-8")


def _parse_moment(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


def _format_moment(moment: datetime | None) -> str | None:
    return None if moment is None else moment.isoformat()


def _now() -> datetime:
    return datetime.now().astimezone()
