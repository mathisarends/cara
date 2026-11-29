from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from harnessed import Plugin, tool
from pydantic import BaseModel
from tzlocal import get_localzone


class LocalDateTime(BaseModel):
    local_datetime: datetime
    weekday: str
    timezone: str


class Clock(Plugin):
    @tool(readonly=True)
    async def local_datetime(self, timezone: str | None = None) -> LocalDateTime:
        """Get today's date, weekday and time on this device, or in a specified IANA timezone."""
        try:
            zone = get_localzone() if timezone is None else ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError("Use an IANA timezone such as Europe/Berlin.") from error
        now = datetime.now(zone).replace(microsecond=0)
        return LocalDateTime(
            local_datetime=now, weekday=now.strftime("%A"), timezone=zone.key
        )
