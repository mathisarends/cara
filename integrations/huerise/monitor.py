import asyncio

from cara.integrations import Event, EventWriter

from .client import HueriseClient

_POLL_SECONDS = 60


class HueriseMonitor:
    name = "alarm-runs"

    def __init__(self, huerise_client: HueriseClient) -> None:
        self._huerise_client = huerise_client

    async def run(self, events: EventWriter) -> None:
        while True:
            runs = await self._huerise_client.list_runs()
            failures = [
                Event(
                    id=f"{run.id}:{run.status}",
                    type=f"alarm.{run.status}",
                    occurred_at=run.finished_at,
                    data={
                        "alarm_id": run.alarm_id,
                        "alarm_name": run.alarm_name,
                        "reason": run.last_error,
                    },
                )
                for run in runs
                if run.status in {"failed", "missed"} and run.finished_at is not None
            ]
            await events.append(failures)
            await asyncio.sleep(_POLL_SECONDS)
