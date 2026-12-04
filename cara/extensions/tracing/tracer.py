import os
import re
from pathlib import Path

from harnessed.integrations.opentelemetry import ContentCapture, OpenTelemetryTracer
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanLimits, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from .settings import TracingSettings
from .turn_log import TurnLog


def create_tracer(
    settings: TracingSettings, traces_directory: Path
) -> OpenTelemetryTracer:
    """A session plugin that traces every turn, model call and tool call with its content.

    Every session shares one provider. It exports at process exit, after the
    last session closed, so the final turn is not lost.
    """
    resource = Resource.create(
        {"service.name": _SERVICE_NAME, "openinference.project.name": settings.project}
    )
    span_limits = SpanLimits(max_span_attributes=_MAX_SPAN_ATTRIBUTES)
    tracer_provider = TracerProvider(resource=resource, span_limits=span_limits)
    if settings.endpoint is not None:
        collector = OTLPSpanExporter(
            endpoint=settings.endpoint, timeout=_EXPORT_TIMEOUT_SECONDS
        )
        collector_export = BatchSpanProcessor(collector)
        tracer_provider.add_span_processor(collector_export)
    if settings.turn_log:
        turn_log = TurnLog(traces_directory)
        turn_log_export = BatchSpanProcessor(turn_log)
        tracer_provider.add_span_processor(turn_log_export)
    secrets = _environment_secrets()
    content_capture = ContentCapture.redacted(*secrets)
    return OpenTelemetryTracer(
        tracer_provider=tracer_provider,
        capture_content=content_capture,
        max_content_length=_MAX_CONTENT_CHARACTERS,
        # Each model span shows the whole context, not only what is new in it.
        full_input_messages=True,
        max_span_attributes=_MAX_SPAN_ATTRIBUTES,
    )


_SERVICE_NAME = "cara"
# A model span carries every message of its request, a few attributes each, so
# a long thread needs far more than OpenTelemetry's default of 128.
_MAX_SPAN_ATTRIBUTES = 16_384
# Long enough for the system prompt and a full web page as one text.
_MAX_CONTENT_CHARACTERS = 65_536
# Short, so a collector that is switched off never holds up Cara's shutdown long.
_EXPORT_TIMEOUT_SECONDS = 5.0
_SECRET_VARIABLE = re.compile(r"KEY|TOKEN|SECRET|PASSWORD", re.IGNORECASE)
# Shorter values, such as a flag, would redact ordinary words.
_MIN_SECRET_LENGTH = 8


def _environment_secrets() -> list[str]:
    """API keys and tokens Cara's tools could echo, kept out of every trace."""
    return [
        value
        for name, value in os.environ.items()
        if _SECRET_VARIABLE.search(name) and len(value) >= _MIN_SECRET_LENGTH
    ]
