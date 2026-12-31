import httpx2
from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter

from .settings import HueriseSettings


class AlarmRun(BaseModel):
    id: str
    alarm_id: str | None = Field(alias="alarmId")
    alarm_name: str | None = Field(alias="alarmName")
    status: str
    finished_at: AwareDatetime | None = Field(alias="finishedAt")
    last_error: str | None = Field(alias="lastError")


_RUNS_ADAPTER = TypeAdapter(list[AlarmRun])


class HueriseClient:
    def __init__(self, settings: HueriseSettings) -> None:
        self._settings = settings

    async def list_runs(self) -> list[AlarmRun]:
        async with httpx2.AsyncClient(
            base_url=self._settings.api_url,
            headers=self._settings.authorization_headers(),
            timeout=5,
        ) as http_client:
            response = await http_client.get("alarm-runs", params={"limit": 200})
            response.raise_for_status()
            return _RUNS_ADAPTER.validate_json(response.content)
