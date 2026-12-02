from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class SituationReport:
    text: str
    since: datetime


class Situation:
    """The latest report per source about what is going on around Cara.

    Sources such as a music service, the lights or a presence sensor report
    whenever their part of the situation changes, also while no conversation
    is open. A report never asks Cara to respond; conversations see the
    current reports the next time the model runs. Call it from the event loop.
    """

    def __init__(self) -> None:
        self._reports: dict[str, SituationReport] = {}

    def update(self, source: str, text: str) -> None:
        """Replace what ``source`` last reported; an unchanged text keeps its time."""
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
