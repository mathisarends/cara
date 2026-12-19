from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class SituationReport:
    text: str
    since: datetime


class Situation:
    def __init__(self) -> None:
        self._reports: dict[str, SituationReport] = {}

    def update(self, source: str, text: str) -> None:
        if not source:
            raise ValueError("A situation report needs a source")
        text = text.strip()
        if not text:
            raise ValueError("A situation report needs text")
        current = self._reports.get(source)
        if current is not None and current.text == text:
            return
        self._reports[source] = SituationReport(text, datetime.now().astimezone())

    def reports(self) -> dict[str, SituationReport]:
        return dict(self._reports)
