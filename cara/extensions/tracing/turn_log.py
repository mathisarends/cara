import logging
from collections import OrderedDict
from collections.abc import Sequence
from pathlib import Path

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from .attributes import AGENT_TURN_SPAN
from .records import TraceRecord

logger = logging.getLogger(__name__)


class TurnLog(SpanExporter):
    """Write each finished trace as one JSON line, with the full context of every model call.

    Lines go to ``turns-<date>.jsonl`` in ``directory``, one file per day the
    trace started; ``TraceRecord`` describes a line. A trace is written once
    its root span ends: the voice turn, or the agent turn of work without
    one. An agent turn that ends after its root follows in a line of its own.
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._open_traces: OrderedDict[int, list[ReadableSpan]] = OrderedDict()
        self._written_traces: OrderedDict[int, None] = OrderedDict()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        records: list[TraceRecord] = []
        for span in spans:
            if span.context is None:
                continue
            trace_id = span.context.trace_id
            self._open_traces.setdefault(trace_id, []).append(span)
            late_turn = (
                span.name == AGENT_TURN_SPAN and trace_id in self._written_traces
            )
            if span.parent is None or late_turn:
                trace_spans = self._open_traces.pop(trace_id)
                record = TraceRecord.from_spans(trace_id, trace_spans)
                records.append(record)
                self._remember_written(trace_id)
        _forget_oldest(self._open_traces)
        if not records:
            return SpanExportResult.SUCCESS
        try:
            self._write(records)
        except OSError:
            logger.exception("Could not write %d traces to the turn log", len(records))
            return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        self._open_traces.clear()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True

    def _remember_written(self, trace_id: int) -> None:
        self._written_traces[trace_id] = None
        _forget_oldest(self._written_traces)

    def _write(self, records: list[TraceRecord]) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        for record in records:
            path = self._directory / f"turns-{record.started_at:%Y-%m-%d}.jsonl"
            line = record.model_dump_json()
            with path.open("a", encoding="utf-8") as log:
                log.write(line + "\n")


# Traces kept open or remembered as written; older ones are dropped, such as
# a trace whose root a crash never ended.
_MAX_REMEMBERED_TRACES = 64


def _forget_oldest[T](traces: OrderedDict[int, T]) -> None:
    while len(traces) > _MAX_REMEMBERED_TRACES:
        traces.popitem(last=False)
