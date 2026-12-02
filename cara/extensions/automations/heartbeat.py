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
from cara.extensions.automations.models import HeartbeatStatus, Notice
from cara.extensions.automations.store import AutomationStore

logger = logging.getLogger(__name__)

# The wait also wakes at this interval, so a changed system clock or a
# resumed machine delays a check by at most this long.
_MAX_SLEEP_SECONDS = 60.0
# The first check looks this far back for automation runs that went wrong.
_FIRST_LOOKBACK = timedelta(days=1)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# Headings and empty bullets or checkboxes structure a checklist without
# asking for anything.
_STRUCTURE_LINE = re.compile(r"#.*|[-*+]\s*(\[\s?\])?")


class Heartbeat:
    """Work through Cara's checklist on a schedule without ever speaking.

    Each check is an isolated turn over ``HEARTBEAT.md`` and the automation
    runs that went wrong since the last check. Whatever the user should hear
    becomes a notice that Cara sees the next time the user talks to her. With
    neither checklist entries nor unsuccessful runs, a check is skipped without
    calling the model. A check missed while Cara was not running is caught up
    once at startup. The store must be entered while the heartbeat runs.
    """

    def __init__(
        self,
        automation_store: AutomationStore,
        schedule: str,
        checklist_path: Path,
        state_path: Path,
    ) -> None:
        if not croniter.is_valid(schedule):
            raise ValueError(f"{schedule!r} is not a valid cron expression")
        self._automation_store = automation_store
        self._schedule = schedule
        self._timezone = get_localzone_name()
        self._checklist_path = checklist_path
        self._state_path = state_path
        self._state: _State | None = None

    async def run(self, isolated_turns: IsolatedTurns) -> None:
        """Check on schedule until cancelled."""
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
                # A failed check must not end the heartbeat; the next one retries.
                logger.exception("The heartbeat check failed")

    def pause(self, until: datetime) -> HeartbeatStatus:
        """Skip every check before ``until``."""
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

    async def take_notices(self) -> list[Notice]:
        """Return what the user has not heard yet and count it as delivered."""
        return await self._automation_store.take_notices()

    async def _check(self, isolated_turns: IsolatedTurns, now: datetime) -> None:
        checked_at = self._current_state().checked_at
        since = now - _FIRST_LOOKBACK if checked_at is None else checked_at
        checklist = await asyncio.to_thread(_read_checklist, self._checklist_path)
        problems = await self._unsuccessful_runs(since)
        if _has_entries(checklist) or problems:
            pending = await self._automation_store.pending_notices()
            prompt = _check_prompt(now, checklist, problems, pending)
            report = await isolated_turns.answer(prompt, _CheckReport)
            notice = (report.notice or "").strip()
            if notice:
                await self._automation_store.add_notice(notice)
                logger.info("The heartbeat check left a notice for the user")
        else:
            logger.debug("Skipping the heartbeat check: nothing to check")
        state = replace(self._current_state(), checked_at=now)
        self._save(state)

    async def _unsuccessful_runs(self, since: datetime) -> list[str]:
        lines = []
        for run in await self._automation_store.unsuccessful_runs(since):
            automation = await self._automation_store.automation(run.automation_id)
            if automation is None:
                continue
            due_at = run.due_at.strftime("%H:%M on %A")
            line = (
                f"- The {automation.kind} '{automation.instruction}' due at "
                f"{due_at}: {run.outcome}"
            )
            if run.detail:
                line += f" ({run.detail})"
            lines.append(line)
        return lines

    def _due_at(self, last_attempt: datetime | None) -> datetime:
        """The first scheduled check after the last one; never checked is due now."""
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

    def _current_state(self) -> "_State":
        if self._state is None:
            self._state = _read_state(self._state_path)
        return self._state

    def _save(self, state: "_State") -> None:
        self._state = state
        _write_state(self._state_path, state)


@dataclass(frozen=True, slots=True)
class _State:
    checked_at: datetime | None = None
    paused_until: datetime | None = None


class _CheckReport(BaseModel):
    notice: str | None = Field(
        default=None,
        description=(
            "What the user should hear the next time they talk to you, in one "
            "or two short spoken sentences. Null when nothing is new for them."
        ),
    )


async def _sleep_until(due_at: datetime) -> None:
    while (remaining := (due_at - _now()).total_seconds()) > 0:
        await asyncio.sleep(min(remaining, _MAX_SLEEP_SECONDS))


def _read_checklist(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _check_prompt(
    now: datetime, checklist: str, problems: list[str], pending: list[Notice]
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
    return _State(
        checked_at=_parse_moment(data.get("checked_at")),
        paused_until=_parse_moment(data.get("paused_until")),
    )


def _write_state(path: Path, state: _State) -> None:
    data = {
        "checked_at": _format_moment(state.checked_at),
        "paused_until": _format_moment(state.paused_until),
    }
    content = json.dumps(data)
    path.write_text(content, encoding="utf-8")


def _parse_moment(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


def _format_moment(moment: datetime | None) -> str | None:
    return None if moment is None else moment.isoformat()


def _now() -> datetime:
    return datetime.now().astimezone()
