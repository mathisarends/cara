from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from harnessed import Plugin, hook, tool
from harnessed.hooks import Next, PreStep, StepDecision
from pydantic import BaseModel
from tzlocal import get_localzone

from cara.situation import Situation

# Before SituationalAwareness shows the model the reports, so it sees today's.
_BEFORE_SITUATION = -10


class LocalDateTime(BaseModel):
    local_datetime: datetime
    weekday: str
    timezone: str


class Clock(Plugin):
    """Keep today's date in the situation and let Cara look up the time.

    Knowing the date, the model resolves "yesterday evening" or "on Saturday"
    without a tool call. The time changes too often for the situation, so the
    model asks for it with local_datetime.
    """

    def __init__(self, situation: Situation) -> None:
        super().__init__()
        self._situation = situation

    @hook(PreStep, priority=_BEFORE_SITUATION)
    async def _report_date(
        self, event: PreStep, next_: Next[StepDecision]
    ) -> StepDecision:
        today = datetime.now(get_localzone())
        report = f"Today is {today:%A, %d %B %Y}."
        self._situation.update("calendar", report)
        return await next_()

    @tool(
        description=(
            "Get the time on this device, or in a specified IANA timezone.\n\n"
            "Today's date is in the calendar situation; this is for the time."
        ),
        readonly=True,
    )
    async def local_datetime(self, timezone: str | None = None) -> LocalDateTime:
        try:
            zone = get_localzone() if timezone is None else ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError("Use an IANA timezone such as Europe/Berlin.") from error
        now = datetime.now(zone).replace(microsecond=0)
        return LocalDateTime(
            local_datetime=now, weekday=now.strftime("%A"), timezone=zone.key
        )
