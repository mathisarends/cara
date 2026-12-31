from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from cara.situation import RoomRouting

from .models import Automation, AutomationStatus, RoomEntry
from .prompts import trigger_prompt
from .store import AutomationStore


class RoomTriggers:
    def __init__(
        self,
        automation_store: AutomationStore,
        room_routing: RoomRouting | None,
        notify_schedule_changed: Callable[[], None],
    ) -> None:
        self._automation_store = automation_store
        self._room_routing = room_routing
        self._notify_schedule_changed = notify_schedule_changed
        self._entered: list[str] = []

    async def add(
        self, instruction: str, room_entry: RoomEntry, *, asked_in: str | None = None
    ) -> Automation:
        starts_at, ends_at = room_entry.starts_at, room_entry.ends_at
        if (starts_at is None) != (ends_at is None):
            raise ValueError("A time window needs both a start and an end")
        if starts_at is not None and starts_at == ends_at:
            raise ValueError("A time window needs a start and an end that differ")
        return await self._automation_store.add_trigger(
            instruction, room_entry, room_id=asked_in
        )

    def room_entered(self, room_id: str) -> None:
        self._entered.append(room_id)
        self._notify_schedule_changed()

    async def claim_entered(self, now: datetime) -> list[TriggerRun]:
        entered, self._entered = self._entered, []
        if not entered:
            return []
        runs = []
        for trigger in await self._automation_store.triggers():
            room_entry = trigger.room_entry
            assert room_entry is not None, "every trigger waits for a room entry"
            if room_entry.room_id not in entered:
                continue
            if not _is_open(room_entry, now.time()):
                continue
            if await self._cools_down(trigger.automation_id, room_entry, now):
                continue
            repeats = room_entry.cooldown_minutes is not None
            run_id = await self._automation_store.claim_trigger(
                trigger.automation_id,
                now,
                AutomationStatus.SCHEDULED if repeats else AutomationStatus.DONE,
            )
            if run_id is None:
                continue
            spoken_in = self._spoken_in(room_entry.room_id, trigger.room_id)
            prompt = trigger_prompt(trigger, room_entry.room_id, spoken_in)
            runs.append(TriggerRun(run_id, prompt, spoken_in))
        return runs

    async def _cools_down(
        self, automation_id: str, room_entry: RoomEntry, now: datetime
    ) -> bool:
        if room_entry.cooldown_minutes is None:
            return False
        last_run_at = await self._automation_store.last_run_at(automation_id)
        cooldown = timedelta(minutes=room_entry.cooldown_minutes)
        return last_run_at is not None and now - last_run_at < cooldown

    def _spoken_in(self, entered_room: str, asked_in: str | None) -> str | None:
        routing = self._room_routing
        if routing is not None and routing.has_speech_output(entered_room):
            return entered_room
        return asked_in


@dataclass(frozen=True, slots=True)
class TriggerRun:
    run_id: int
    prompt: str
    room_id: str | None


def _is_open(room_entry: RoomEntry, moment: time) -> bool:
    starts_at, ends_at = room_entry.starts_at, room_entry.ends_at
    if starts_at is None or ends_at is None:
        return True
    if starts_at < ends_at:
        return starts_at <= moment < ends_at
    return moment >= starts_at or moment < ends_at
