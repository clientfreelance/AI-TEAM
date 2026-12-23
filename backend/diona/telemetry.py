"""OpenTelemetry spans, exported when OTEL_EXPORTER_OTLP_ENDPOINT is set (Langfuse accepts OTLP)."""
import os
from contextlib import contextmanager

_tracer = None


def setup():
    global _tracer
    if not os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    _tracer = trace.get_tracer("diona")


@contextmanager
def span(name: str, **attributes):
    if not _tracer:
        yield
        return
    with _tracer.start_as_current_span(name, attributes=attributes):
        yield
