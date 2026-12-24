"""A server that answers slowly must not cost the batch it already received.

A read timeout is not retried (the server may have stored the batch), so before
this the batch was counted as lost once the 4 s request timeout passed. Real
sockets, with the timeouts scaled down.
"""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.trace import SpanContext, TraceFlags

from amund import otel_provider
from amund._internal import diagnostics

STOCK_TIMEOUT = 0.2


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(otel_provider, "_SLOW_SERVER_TIMEOUT_SECONDS", 2.0)
    diagnostics._reset_for_testing()
    yield
    diagnostics._reset_for_testing()


@pytest.fixture
def slow_server():
    """Answers 200 after ``delay`` seconds and counts the requests."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            server.requests += 1
            self.rfile.read(int(self.headers["Content-Length"]))
            server.released.wait(server.delay)
            try:
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
            except OSError:
                pass  # the client gave up

        def log_message(self, *_args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.requests = 0
    server.delay = 0.6
    server.released = threading.Event()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.released.set()
    server.shutdown()
    server.server_close()


def _exporter(server):
    return otel_provider._DropReportingOTLPSpanExporter(
        endpoint=f"http://127.0.0.1:{server.server_port}/v1/traces",
        timeout=STOCK_TIMEOUT,
    )


def _span() -> ReadableSpan:
    context = SpanContext(1, 2, False, TraceFlags(TraceFlags.SAMPLED))
    return ReadableSpan(name="s", context=context, start_time=1, end_time=2)


def test_slow_answer_is_delivered_once_and_not_counted_as_lost(slow_server):
    assert _exporter(slow_server).export([_span()]) is SpanExportResult.SUCCESS
    assert slow_server.requests == 1
    assert diagnostics._drain_counters() == []


def test_shutdown_shares_one_slow_wait_between_batches(slow_server, monkeypatch):
    monkeypatch.setattr(otel_provider, "_SLOW_SERVER_TIMEOUT_SECONDS", 0.8)
    slow_server.delay = 30
    exporter = _exporter(slow_server)
    exporter._amund_session.amund_begin_shutdown()
    started = time.monotonic()
    for _ in range(3):
        assert exporter.export([_span()]) is SpanExportResult.FAILURE
    # One 0.8 s wait, then the stock 0.2 s for each of the other two.
    assert 0.7 < time.monotonic() - started < 2.0


def test_connect_timeout_is_unchanged():
    session = otel_provider._StatusRecordingSession(threading.local())
    assert session._amund_timeout(STOCK_TIMEOUT) == (STOCK_TIMEOUT, 2.0)
    assert session._amund_timeout(None) is None
    assert session._amund_timeout((1, 5)) == (1, 5)
