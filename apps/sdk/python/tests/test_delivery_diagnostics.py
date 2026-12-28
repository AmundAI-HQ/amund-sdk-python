"""Tests for amund-agile#615: local delivery_stats() and delivery-reporting flush()."""

from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock

import httpx
import pytest

import amund
from amund.transport import BatchTransport


def test_delivery_stats_and_flush_uninitialized() -> None:
    amund._reset_for_testing()
    stats = amund.delivery_stats()
    assert stats == {
        "spans_sent": 0,
        "spans_dropped": 0,
        "spans_unconfirmed": 0,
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


@pytest.mark.parametrize(
    ("failures", "expected"),
    [
        # Sent and never answered: the server may have saved it.
        ([httpx.ReadTimeout("slow")] * 3, (0, 1)),
        # One attempt went unanswered, so a later refused connection proves nothing.
        ([httpx.ReadTimeout("slow"), httpx.ConnectError("down")] * 2, (0, 1)),
        # Never sent.
        ([httpx.ConnectError("down")] * 3, (1, 0)),
        ([httpx.ConnectTimeout("down")] * 3, (1, 0)),
        # The server's own refusal is an answer.
        ([httpx.ReadTimeout("slow"), 401], (1, 0)),
    ],
)
def test_json_transport_separates_no_answer_from_a_drop(
    monkeypatch: pytest.MonkeyPatch, failures: list, expected: tuple[int, int]
) -> None:
    monkeypatch.setattr("amund.transport._backoff_delay", lambda _attempt: 0.0)
    outcomes = iter(failures)

    def post(*args, **kwargs):
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = outcome
        resp.headers = {}
        resp.text = ""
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
        transport._client.post = post  # type: ignore[union-attr]
        assert transport.track({"logs": [{"body": "x"}]})
        assert transport.flush(timeout_seconds=5.0) is False
        stats = transport.delivery_stats()
        assert (stats["spans_dropped"], stats["spans_unconfirmed"]) == expected
    finally:
        transport.shutdown()
