"""flush() and delivery_stats() must cover traces, not just the JSON transport.

Runs go out through the OTLP exporter. Before this, a rejected key left
``flush()`` returning True and ``delivery_stats()`` at zero.
"""

from __future__ import annotations

import gzip
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING

import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)

import amund
from amund._internal import diagnostics

if TYPE_CHECKING:
    from collections.abc import Iterator


class _Server(ThreadingHTTPServer):
    status = 200
    delay = 0.0
    hits = 0
    spans = 0


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if "/otlp/" in self.path:
            request = ExportTraceServiceRequest.FromString(gzip.decompress(body))
            self.server.spans += sum(
                len(scope.spans)
                for resource in request.resource_spans
                for scope in resource.scope_spans
            )
        # The SDK's own diagnostics post here too; count trace sends only.
        if "/otlp/" in self.path:
            self.server.hits += 1
            time.sleep(self.server.delay)
        self.send_response(self.server.status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Server]:
    # Keep the diagnostics sender from draining the counters under test.
    monkeypatch.setattr(diagnostics, "_get_sender", lambda: None)
    diagnostics._counters.clear()
    srv = _Server(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    amund._reset_for_testing()
    srv.shutdown()
    srv.server_close()


def _init(server: _Server, flush_interval: float = 60.0) -> None:
    amund.init(
        api_key="mhq_test_key",  # pragma: allowlist secret
        endpoint=f"http://127.0.0.1:{server.server_port}/api/v1/traces/batch",
        flush_interval=flush_interval,
    )


def _run() -> None:
    with amund.run("delivery-test"), amund.span("step"):
        pass


def test_delivered_trace_is_counted_as_sent(server: _Server) -> None:
    _init(server)
    _run()
    assert amund.flush() is True
    stats = amund.delivery_stats()
    assert stats["spans_sent"] == 2
    assert stats["spans_dropped"] == 0
    assert stats["in_flight"] == 0
    assert stats["last_export_success_at"] is not None


def test_rejected_key_fails_flush_and_is_counted(server: _Server) -> None:
    server.status = 401
    _init(server)
    _run()
    assert amund.flush() is False
    stats = amund.delivery_stats()
    assert stats["spans_sent"] == 0
    assert stats["spans_dropped"] == 2
    assert stats["last_export_error"] == "HTTP 401"
    assert stats["last_export_error_at"] is not None


def test_flush_reports_a_batch_already_being_sent(server: _Server) -> None:
    server.status = 401
    server.delay = 0.5
    _init(server, flush_interval=0.05)
    _run()
    deadline = time.monotonic() + 5
    while server.hits == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert amund.delivery_stats()["in_flight"] == 2
    assert amund.flush() is False
    assert amund.delivery_stats()["in_flight"] == 0


def test_oversized_batch_that_is_split_counts_each_span_once(server: _Server) -> None:
    server.status = 413
    _init(server)
    _run()
    assert amund.flush() is False
    assert amund.delivery_stats()["spans_dropped"] == 2


def test_waiting_spans_are_counted_as_queued(server: _Server) -> None:
    _init(server)
    _run()
    assert amund.delivery_stats()["queued"] == 2
    assert amund.flush() is True
    assert amund.delivery_stats()["queued"] == 0


def test_spans_lost_to_a_full_queue_are_counted(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AMUND_MAX_QUEUE_SIZE", "20")
    monkeypatch.setenv("AMUND_MAX_BATCH_SIZE", "10")
    server.delay = 0.3
    _init(server)
    with amund.run("overflow-test"):
        for _ in range(99):
            with amund.span("step"):
                pass
    amund.flush()
    stats = amund.delivery_stats()
    assert stats["spans_dropped"] > 0
    assert stats["last_export_error"] == "queue_full"
    assert stats["spans_sent"] == server.spans
    assert stats["spans_sent"] + stats["spans_dropped"] == 100
    assert stats["queued"] == 0


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_forked_child_does_not_inherit_the_queued_count(server: _Server) -> None:
    _init(server)
    _run()
    read_fd, write_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            _run()
            os.write(write_fd, str(amund.delivery_stats()["queued"]).encode())
        finally:
            os._exit(0)
    os.waitpid(pid, 0)
    assert os.read(read_fd, 16) == b"2"
    os.close(read_fd)
    os.close(write_fd)


def test_slow_answer_is_waited_for(server: _Server) -> None:
    # Dev ingest answered in 4 to 7s under load; giving up at 4s reported saved
    # spans as dropped.
    server.delay = 4.6
    _init(server)
    _run()
    assert amund.flush() is True
    stats = amund.delivery_stats()
    assert (stats["spans_sent"], stats["spans_dropped"]) == (2, 0)


def test_no_answer_is_unconfirmed_not_dropped(
    server: _Server,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr("amund.client._SEND_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr("amund.client._ANSWER_TIMEOUT_SECONDS", 0.4)
    server.delay = 1.0
    _init(server)
    _run()
    assert amund.flush() is False
    stats = amund.delivery_stats()
    assert server.spans == 2  # the server did get them
    assert stats["spans_dropped"] == 0
    assert stats["spans_unconfirmed"] == 2
    assert stats["last_export_error"] == "timed out (may have been received)"
    assert dict(diagnostics._counters) == {("unconfirmed", "span"): 2}
    assert "may have been received" in caplog.text
    assert "dropped" not in caplog.text
    assert "could not reach" not in caplog.text


def test_refused_connection_is_still_a_drop(server: _Server) -> None:
    _init(server)
    server.shutdown()
    server.server_close()
    _run()
    assert amund.flush() is False
    stats = amund.delivery_stats()
    assert (stats["spans_dropped"], stats["spans_unconfirmed"]) == (2, 0)
    assert ("unconfirmed", "span") not in diagnostics._counters


def test_exit_does_not_wait_for_a_slow_answer(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("amund.client._SEND_TIMEOUT_SECONDS", 0.3)
    server.delay = 5.0
    _init(server)
    _run()
    started = time.monotonic()
    amund.shutdown()
    assert time.monotonic() - started < 3
    assert dict(diagnostics._counters).get(("send_failed", "span")) is None
