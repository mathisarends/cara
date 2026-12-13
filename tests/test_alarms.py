import asyncio
import sqlite3
from datetime import datetime, time, timedelta

import pytest
from harnessed import Agent
from harnessed.testing import ScriptedModel

from cara.agent import IsolatedTurns, ProactivePrompts
from cara.extensions.automations import (
    AutomationStatus,
    AutomationStore,
    DayPlan,
    Scheduler,
    Weekday,
)

EVERY_DAY = tuple(Weekday)
WAKE_AT = time(6, 45)


def test_a_single_day_can_be_switched_off_moved_and_restored(tmp_path):
    async def exercise():
        async with _scheduler(tmp_path) as scheduler:
            tomorrow = _today() + timedelta(days=1)
            weekday = EVERY_DAY[tomorrow.weekday()]
            alarm = await scheduler.alarm_planner.add_alarm(WAKE_AT, days=(weekday,))
            off = await scheduler.alarm_planner.plan_alarm_day(tomorrow, DayPlan.OFF)
            moved = await scheduler.alarm_planner.plan_alarm_day(
                tomorrow, DayPlan.RING, rings_at=time(5, 30)
            )
            usual = await scheduler.alarm_planner.plan_alarm_day(tomorrow, None)
            overview = await scheduler.alarm_planner.alarm_overview(days_ahead=3)
        return alarm, tomorrow, off, moved, usual, overview

    alarm, tomorrow, off, moved, usual, overview = asyncio.run(exercise())

    assert off.next_ring_at is not None
    assert off.next_ring_at.date() == tomorrow + timedelta(days=7)
    assert moved.next_ring_at is not None
    assert (moved.next_ring_at.date(), moved.next_ring_at.time()) == (
        tomorrow,
        time(5, 30),
    )
    assert usual.next_ring_at == alarm.next_ring_at
    assert usual.schedule.exceptions == ()
    (tomorrows_ring,) = [ring for ring in overview.upcoming if ring.day == tomorrow]
    assert tomorrows_ring.rings_at == WAKE_AT
    assert not tomorrows_ring.changed


def test_a_day_change_needs_an_alarm_id_when_several_alarms_are_planned(tmp_path):
    async def exercise():
        async with _scheduler(tmp_path) as scheduler:
            await scheduler.alarm_planner.add_alarm(WAKE_AT, days=EVERY_DAY)
            await scheduler.alarm_planner.add_alarm(
                time(7, 0), days=EVERY_DAY, label="Backup"
            )
            tomorrow = _today() + timedelta(days=1)
            with pytest.raises(ValueError, match="Several alarms"):
                await scheduler.alarm_planner.plan_alarm_day(tomorrow, DayPlan.OFF)

    asyncio.run(exercise())


def test_ringing_on_a_day_without_an_alarm_sets_a_one_time_alarm(tmp_path):
    async def exercise():
        async with _scheduler(tmp_path) as scheduler:
            weekly = await scheduler.alarm_planner.add_alarm(
                WAKE_AT, days=(Weekday.MONDAY,)
            )
            day = _today() + timedelta(days=1)
            if day.weekday() == 0:
                day += timedelta(days=1)
            extra = await scheduler.alarm_planner.plan_alarm_day(
                day, DayPlan.RING, rings_at=time(9, 0)
            )
        return weekly, day, extra

    weekly, day, extra = asyncio.run(exercise())

    assert extra.automation_id != weekly.automation_id
    assert extra.schedule.once_on == day
    assert extra.schedule.days == ()


def test_a_due_alarm_wakes_the_user_as_they_asked_and_rings_again_later(tmp_path):
    wake_up = "Use the huerise CLI for a 15 minute sunrise"

    async def exercise():
        async with _scheduler(tmp_path) as scheduler:
            alarm = await scheduler.alarm_planner.add_alarm(
                WAKE_AT, days=EVERY_DAY, label="Arbeit", wake_up=wake_up
            )
            _make_due(tmp_path, alarm.automation_id)
            proactive_prompts = ProactivePrompts()
            agent = Agent(model=ScriptedModel([]))
            runner = asyncio.create_task(
                scheduler.run(proactive_prompts, IsolatedTurns(agent))
            )
            try:
                async with asyncio.timeout(5):
                    prompt = await anext(aiter(proactive_prompts.prompts()))
            finally:
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)
            (after,) = await scheduler.automations()
        return prompt, after

    prompt, after = asyncio.run(exercise())

    assert prompt.prompt.startswith("[Automation]")
    assert "'Arbeit'" in prompt.prompt
    assert wake_up in prompt.prompt
    assert after.status is AutomationStatus.SCHEDULED
    assert after.next_run_at is not None
    assert (
        after.next_run_at > datetime.now().astimezone()
    )  # smelt: ignore[tests/nondeterministic-data] -- the scheduler under test reads the wall clock.


def _scheduler(tmp_path):
    automation_store = AutomationStore(tmp_path / "automations.sqlite3")
    return Scheduler(automation_store)


def _today():
    return (
        datetime.now().astimezone().date()
    )  # smelt: ignore[tests/nondeterministic-data] -- alarms are planned relative to the wall clock.


def _make_due(tmp_path, automation_id):
    # A ring that fell due a minute ago, as if the clock had just reached it.
    due_at = (
        datetime.now().astimezone() - timedelta(minutes=1)
    )  # smelt: ignore[tests/nondeterministic-data] -- the scheduler under test reads the wall clock.
    with sqlite3.connect(tmp_path / "automations.sqlite3") as connection:
        connection.execute(
            "UPDATE automations SET next_run_at = ? WHERE id = ?",
            (due_at.timestamp(), automation_id),
        )
