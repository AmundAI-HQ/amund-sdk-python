"""amund-agile#315: a 413 splits the batch and resends it instead of dropping it."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.trace import SpanContext, TraceFlags

from amund import otel_provider
from amund._internal import diagnostics
from amund.transport import BatchTransport

ENDPOINT = "https://test.api/api/v1/traces/batch"


def _span(i: int) -> ReadableSpan:
    return ReadableSpan(
        name=f"s{i}",
        context=SpanContext(
            trace_id=0x1234567890ABCDEF1234567890ABCDEF,
            span_id=i + 1,
            is_remote=False,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
        ),
        start_time=1,
        end_time=2,
    )


@pytest.fixture
def drops(monkeypatch):
    seen: list[tuple] = []
    monkeypatch.setattr(
        diagnostics, "record_drop", lambda *a, **k: seen.append((*a, k))
    )
    return seen


def _exporter(monkeypatch, accepts):
    """Exporter whose server answers 413 unless ``accepts(spans)``."""
    exporter = otel_provider._DropReportingOTLPSpanExporter(
        endpoint="http://localhost:1/api/v1/otlp/v1/traces", timeout=1
    )
    delivered: list[str] = []

    def _send(_self, spans):
        ok = accepts(spans)
        exporter._attempt_state.attempts = 1
        exporter._attempt_state.status = 200 if ok else 413
        if not ok:
            return SpanExportResult.FAILURE
        delivered.extend(s.name for s in spans)
        return SpanExportResult.SUCCESS

    monkeypatch.setattr(otel_provider.OTLPSpanExporter, "export", _send)
    return exporter, delivered


def test_oversized_span_batch_is_split_until_it_fits(monkeypatch, drops):
    exporter, delivered = _exporter(monkeypatch, lambda spans: len(spans) <= 3)
    result = exporter.export([_span(i) for i in range(10)])
    assert result is SpanExportResult.SUCCESS
    assert delivered == [f"s{i}" for i in range(10)]
    assert drops == []


def test_only_the_span_that_can_never_fit_is_dropped(monkeypatch, drops):
    exporter, delivered = _exporter(
        monkeypatch, lambda spans: all(s.name != "s2" for s in spans)
    )
    result = exporter.export([_span(i) for i in range(5)])
    assert result is SpanExportResult.FAILURE
    assert delivered == ["s0", "s1", "s3", "s4"]
    assert len(drops) == 1
    assert drops[0][1:3] == ("span", 1)


def test_batch_transport_splits_on_413():
    received: list[int] = []

    def _answer(request: httpx.Request) -> httpx.Response:
        runs = json.loads(request.content)["runs"]
        if len(runs) > 2:
            return httpx.Response(413)
        received.extend(r["n"] for r in runs)
        return httpx.Response(202)

    with respx.mock(assert_all_called=False) as mock:
        mock.post(ENDPOINT).mock(side_effect=_answer)
        transport = BatchTransport(
            endpoint=ENDPOINT,
            api_key="av_test",  # pragma: allowlist secret
            flush_interval=0.05,
        )
        try:
            for n in range(7):
                transport.track({"n": n})
        finally:
            transport.shutdown()
    assert received == list(range(7))
