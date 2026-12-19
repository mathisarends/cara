import os
import re
from pathlib import Path

from harnessed import Plugin

from .settings import TracingSettings


class Tracing:
    def __init__(self, settings: TracingSettings, traces_directory: Path) -> None:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import SpanLimits, TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        from .turn_log import TurnLog

        resource = Resource.create(
            {
                "service.name": _SERVICE_NAME,
                "openinference.project.name": settings.project,
            }
        )
        span_limits = SpanLimits(max_span_attributes=_MAX_SPAN_ATTRIBUTES)
        self._tracer_provider = TracerProvider(
            resource=resource, span_limits=span_limits
        )
        if settings.endpoint is not None:
            collector = OTLPSpanExporter(
                endpoint=settings.endpoint, timeout=_EXPORT_TIMEOUT_SECONDS
            )
            collector_export = BatchSpanProcessor(collector)
            self._tracer_provider.add_span_processor(collector_export)
        if settings.turn_log:
            turn_log = TurnLog(traces_directory)
            turn_log_export = BatchSpanProcessor(turn_log)
            self._tracer_provider.add_span_processor(turn_log_export)

    def agent_tracer(self) -> Plugin:
        from harnessed.integrations.opentelemetry import (
            ContentCapture,
            OpenTelemetryTracer,
        )

        secrets = _environment_secrets()
        content_capture = ContentCapture.redacted(*secrets)
        return OpenTelemetryTracer(
            tracer_provider=self._tracer_provider,
            capture_content=content_capture,
            max_content_length=_MAX_CONTENT_CHARACTERS,
            full_input_messages=True,
            max_span_attributes=_MAX_SPAN_ATTRIBUTES,
        )

    def runtime_tracer(self) -> Plugin:
        from harnessed.integrations.opentelemetry import OpenTelemetryTracer

        return OpenTelemetryTracer(
            tracer_provider=self._tracer_provider,
            max_span_attributes=_MAX_SPAN_ATTRIBUTES,
        )

    def flush(self) -> None:
        self._tracer_provider.force_flush()


_SERVICE_NAME = "cara"
_MAX_SPAN_ATTRIBUTES = 16_384
_MAX_CONTENT_CHARACTERS = 65_536
_EXPORT_TIMEOUT_SECONDS = 5.0
_SECRET_VARIABLE = re.compile(r"KEY|TOKEN|SECRET|PASSWORD", re.IGNORECASE)
_MIN_SECRET_LENGTH = 8


def _environment_secrets() -> list[str]:
    return [
        value
        for name, value in os.environ.items()
        if _SECRET_VARIABLE.search(name) and len(value) >= _MIN_SECRET_LENGTH
    ]
