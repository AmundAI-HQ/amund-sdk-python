"""flush() and delivery_stats() must cover traces, not just the JSON transport.

Runs go out through the OTLP exporter. Before this, a rejected key left
``flush()`` returning True and ``delivery_stats()`` at zero.
"""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING

import pytest

import amund

if TYPE_CHECKING:
    from collections.abc import Iterator


class _Server(ThreadingHTTPServer):
    status = 200
    delay = 0.0
    hits = 0


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        # The SDK's own diagnostics post here too; count trace sends only.
        self.server.hits += "/otlp/" in self.path
        time.sleep(self.server.delay)
        self.send_response(self.server.status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def server() -> Iterator[_Server]:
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
