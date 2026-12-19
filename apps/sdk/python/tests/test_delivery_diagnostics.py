"""Tests for amund-agile#615: local delivery_stats() and delivery-reporting flush()."""

from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock

import httpx

import amund
from amund.transport import BatchTransport


def test_delivery_stats_and_flush_uninitialized() -> None:
    amund._reset_for_testing()
    stats = amund.delivery_stats()
    assert stats == {
        "spans_sent": 0,
        "spans_dropped": 0,
        "in_flight": 0,
        "queued": 0,
        "last_export_error": None,
        "last_export_error_at": None,
        "last_export_success_at": None,
    }
    assert amund.flush() is True


def test_flush_waits_for_in_flight_batch_and_reports_success() -> None:
    started = threading.Event()
    release = threading.Event()

    def slow_post(*args, **kwargs):
        started.set()
        release.wait(timeout=5.0)
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 200
        resp.headers = {}
        resp.text = "ok"
        return resp

    transport = BatchTransport(
        "http://127.0.0.1:9/api/v1/traces/batch",
        "mhq_test_key",
        flush_interval=0.02,
    )
    try:
        # Wait briefly for background thread to construct httpx.Client
        deadline = time.monotonic() + 2.0
        while transport._client is None and time.monotonic() < deadline:
            time.sleep(0.01)
        transport._client.post = slow_post  # type: ignore[union-attr]

        assert transport.track({"traces": [{"trace": {"id": "t1"}, "spans": []}]})
        assert started.wait(timeout=2.0), "background worker did not start POST"

        # Queue is now empty, but the batch is still in flight!
        assert transport._queue.empty
        assert transport.delivery_stats()["in_flight"] == 1

        flushed: list[bool] = []
        t = threading.Thread(
            target=lambda: flushed.append(transport.flush(timeout_seconds=5.0))
        )
        t.start()
        time.sleep(0.05)
        assert flushed == [], "flush() returned while batch was still in flight"

        release.set()
        t.join(timeout=3.0)
        assert flushed == [True]

        stats = transport.delivery_stats()
        assert stats["spans_sent"] == 1
        assert stats["spans_dropped"] == 0
        assert stats["in_flight"] == 0
        assert stats["queued"] == 0
        assert stats["last_export_error"] is None
        assert stats["last_export_success_at"] is not None
    finally:
        transport.shutdown()


def test_flush_returns_false_and_records_drop_on_http_error() -> None:
    def fail_post(*args, **kwargs):
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 401
        resp.headers = {}
        resp.text = "unauthorized"
        return resp

    transport = BatchTransport(
        "http://127.0.0.1:9/api/v1/traces/batch",
        "mhq_test_key",
        flush_interval=0.02,
    )
    try:
        deadline = time.monotonic() + 2.0
        while transport._client is None and time.monotonic() < deadline:
            time.sleep(0.01)
        transport._client.post = fail_post  # type: ignore[union-attr]

        assert transport.track({"traces": [{"trace": {"id": "t1"}, "spans": []}]})
        ok = transport.flush(timeout_seconds=5.0)
        assert ok is False

        stats = transport.delivery_stats()
        assert stats["spans_sent"] == 0
        assert stats["spans_dropped"] == 1
        assert stats["last_export_error"] == "HTTP 401"
        assert stats["last_export_error_at"] is not None
    finally:
        transport.shutdown()
