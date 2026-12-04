import json
import logging
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from .records import TURN_SPAN, TurnRecord, record_turn

logger = logging.getLogger(__name__)


class TurnLog(SpanExporter):
    """Write each finished turn as one JSON line, with the full context of every model call.

    Lines go to ``turns-<date>.jsonl`` in ``directory``, one file per day the
    turn started; ``TurnRecord`` describes a line. Inline images are left out.
    The spans of a turn end before the turn itself, so they wait here until
    it does.
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._open_turns: OrderedDict[int, list[ReadableSpan]] = OrderedDict()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        records: list[TurnRecord] = []
        for span in spans:
            context = span.context
            if context is None:
                continue
            if span.name == TURN_SPAN:
                inner = self._open_turns.pop(context.trace_id, [])
                record = record_turn(span, inner)
                records.append(record)
                continue
            self._open_turns.setdefault(context.trace_id, []).append(span)
            if len(self._open_turns) > _MAX_OPEN_TURNS:
                self._open_turns.popitem(last=False)
        if not records:
            return SpanExportResult.SUCCESS
        try:
            self._write(records)
        except OSError:
            logger.exception("Could not write %d turns to the turn log", len(records))
            return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        self._open_turns.clear()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True

    def _write(self, records: list[TurnRecord]) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        for record in records:
            day = record.started_at[:10]
            path = self._directory / f"turns-{day}.jsonl"
            fields = asdict(record)
            line = json.dumps(fields, ensure_ascii=False)
            with path.open("a", encoding="utf-8") as log:
                log.write(line + "\n")


# Turns whose spans arrived but whose turn span has not; older ones are dropped,
# such as a turn that a crash left open.
_MAX_OPEN_TURNS = 64
