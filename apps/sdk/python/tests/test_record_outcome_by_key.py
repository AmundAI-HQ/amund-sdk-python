"""Tests for ``amund.record_outcome_by_key`` and ``derive_rest_base_url``."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

import httpx
import pytest
import respx

import amund
from amund import (
    DEFAULT_OUTCOME_SOURCE,
    MAX_OUTCOME_EVENTS_PER_BATCH,
    __version__,
    derive_rest_base_url,
    record_outcome_by_key,
)
from amund.outcomes import send_record_outcomes_by_key, serialize_outcome_event

_TEST_KEY = "av_test"  # pragma: allowlist secret
_BASE_URL = "https://api.example.test"
_OUTCOMES_URL = f"{_BASE_URL}/api/v1/outcomes/by-key"


@pytest.fixture(autouse=True)
def _no_retry_sleep(monkeypatch):
    """Keep retry backoff out of test wall time; record the sleeps."""
    sleeps: list[float] = []
    monkeypatch.setattr("amund.outcomes.time.sleep", sleeps.append)
    return sleeps


@pytest.fixture(autouse=True)
def _clean_sdk():
    amund._reset_for_testing()
    yield
    amund._reset_for_testing()


class TestExports:
    def test_public_exports_present(self):
        for symbol in (
            "record_outcome_by_key",
            "derive_rest_base_url",
            "MAX_OUTCOME_EVENTS_PER_BATCH",
            "DEFAULT_OUTCOME_SOURCE",
            "DEFAULT_OUTCOME_TIMEOUT_SECONDS",
        ):
            assert symbol in amund.__all__
            assert hasattr(amund, symbol)
        assert MAX_OUTCOME_EVENTS_PER_BATCH == 100
        assert DEFAULT_OUTCOME_SOURCE == "sdk_by_key"


class TestDeriveRestBaseUrl:
    @pytest.mark.parametrize(
        ("endpoint", "expected"),
        [
            (
                "https://api.amundai.com/api/v1/traces/batch",
                "https://api.amundai.com",
            ),
            (
                "https://api.amundai.com/api/v1/otlp/v1/traces",
                "https://api.amundai.com",
            ),
            ("https://api.amundai.com/v1/traces", "https://api.amundai.com"),
            ("https://api.amundai.com/traces/batch", "https://api.amundai.com"),
            ("https://api.amundai.com/api/v1", "https://api.amundai.com"),
            ("https://api.amundai.com/api/v1/", "https://api.amundai.com"),
            ("https://api.amundai.com", "https://api.amundai.com"),
            ("https://api.amundai.com/", "https://api.amundai.com"),
            ("http://localhost:8000", "http://localhost:8000"),
            (
                "http://localhost:8000/api/v1/traces/batch",
                "http://localhost:8000",
            ),
            (
                "https://api.amundai.com/api/v1/traces/batch?foo=1&bar=2#frag",
                "https://api.amundai.com",
            ),
            (
                "https://proxy.example.com/amund/api/v1/traces/batch",
                "https://proxy.example.com/amund",
            ),
            (
                "https://proxy.example.com/amund/v1/traces",
                "https://proxy.example.com/amund",
            ),
            (
                "https://api.amundai.com/api/v1/api/v1/traces/batch",
                "https://api.amundai.com",
            ),
            (
                "https://proxy.example.com/amund/api/v1/traces/batch/traces",
                "https://proxy.example.com/amund",
            ),
            (
                "  https://api.amundai.com/API/V1/TRACES/BATCH/  ",
                "https://api.amundai.com",
            ),
        ],
    )
    def test_derives_rest_base_url(self, endpoint: str, expected: str):
        assert derive_rest_base_url(endpoint) == expected

    @pytest.mark.parametrize(
        "bad_endpoint",
        [
            "",
            "   ",
            "not-a-url",
            "/api/v1/traces/batch",
            "https://",
            "://api.amundai.com",
        ],
    )
    def test_invalid_or_empty_endpoint_raises(self, bad_endpoint: str):
        with pytest.raises(ValueError, match="amund:"):
            derive_rest_base_url(bad_endpoint)


class TestRecordOutcomeByKeySingle:
    @respx.mock
    def test_single_event_via_kwargs(self, monkeypatch):
        monkeypatch.setenv("AMUND_API_KEY", _TEST_KEY)
        monkeypatch.setenv("AMUND_ENDPOINT", f"{_BASE_URL}/api/v1/traces/batch")

        route = respx.post(_OUTCOMES_URL).mock(
            return_value=httpx.Response(
                200,
                json={"matched": 1, "updated": 1, "trace_ids": ["trace-1"]},
            )
        )

        occurred = datetime(2026, 12, 7, 15, 30, 0, tzinfo=UTC)
        state_at = datetime(2026, 12, 7, 15, 29, 0, tzinfo=UTC)
        watermark = datetime(2026, 12, 7, 15, 31, 0, tzinfo=UTC)

        result = record_outcome_by_key(
            key_type="zendesk_ticket",
            key_value="4812",
            success=True,
            outcome="resolved",
            occurred_at=occurred,
            event_id="evt-001",
            state={
                "record_state": "closed",
                "state_occurred_at": state_at,
                "source_event_id": "zd-99",
                "source_sequence": 4,
                "observation": {
                    "complete": True,
                    "healthy": True,
                    "watermark": watermark,
                },
            },
        )

        assert result == {"matched": 1, "updated": 1, "trace_ids": ["trace-1"]}
        assert route.call_count == 1
        req = route.calls[0].request
        assert str(req.url) == _OUTCOMES_URL
        assert req.headers["Authorization"] == f"Bearer {_TEST_KEY}"
        assert req.headers["User-Agent"] == f"amund-python/{__version__}"
        assert req.headers["Content-Type"] == "application/json"

        payload = json.loads(req.content)
        assert payload == {
            "key_type": "zendesk_ticket",
            "key_value": "4812",
            "source": "sdk_by_key",
            "success": True,
            "outcome": "resolved",
            "occurred_at": occurred.isoformat(),
            "event_id": "evt-001",
            "state": {
                "source": "sdk_by_key",
                "record_state": "closed",
                "state_occurred_at": state_at.isoformat(),
                "source_event_id": "zd-99",
                "source_sequence": 4,
                "observation": {
                    "complete": True,
                    "healthy": True,
                    "watermark": watermark.isoformat(),
                },
            },
        }

    @respx.mock
    def test_single_event_via_dict_with_custom_state_source_and_dry_run(
        self, monkeypatch
    ):
        monkeypatch.setenv("AMUND_API_KEY", _TEST_KEY)
        monkeypatch.setenv("AMUND_ENDPOINT", f"{_BASE_URL}/api/v1/otlp/v1/traces")

        route = respx.post(_OUTCOMES_URL).mock(
            return_value=httpx.Response(200, json={"matched": 1, "dry_run": True})
        )

        result = record_outcome_by_key(
            {
                "key_type": "invoice_id",
                "key_value": "INV-42",
                "success": False,
                "outcome": "chargeback",
                "occurred_at": "2026-12-07T12:00:00Z",
                "event_id": "evt-dict-1",
                "state": {
                    "record_state": "disputed",
                    "source": "stripe_sync",
                },
            },
            dry_run=True,
        )

        assert result == {"matched": 1, "dry_run": True}
        assert route.call_count == 1
        payload = json.loads(route.calls[0].request.content)
        assert payload == {
            "key_type": "invoice_id",
            "key_value": "INV-42",
            "source": "sdk_by_key",
            "success": False,
            "outcome": "chargeback",
            "occurred_at": "2026-12-07T12:00:00Z",
            "event_id": "evt-dict-1",
            "state": {
                "source": "stripe_sync",
                "record_state": "disputed",
            },
            "dry_run": True,
        }

    @respx.mock
    def test_state_only_event_omits_success(self, monkeypatch):
        monkeypatch.setenv("AMUND_API_KEY", _TEST_KEY)
        monkeypatch.setenv("AMUND_ENDPOINT", _BASE_URL)

        route = respx.post(_OUTCOMES_URL).mock(
            return_value=httpx.Response(200, json={"matched": 1, "updated": 1})
        )

        result = record_outcome_by_key(
            key_type="order_id",
            key_value="ORD-77",
            state={"record_state": "shipped"},
        )

        assert result == {"matched": 1, "updated": 1}
        payload = json.loads(route.calls[0].request.content)
        assert "success" not in payload
        assert "outcome" not in payload
        assert len(payload.pop("event_id")) == 32  # generated by the SDK
        assert payload == {
            "key_type": "order_id",
            "key_value": "ORD-77",
            "source": "sdk_by_key",
            "state": {
                "source": "sdk_by_key",
                "record_state": "shipped",
            },
        }

    @respx.mock
    def test_uses_init_config_and_explicit_overrides(self, monkeypatch):
        monkeypatch.setattr("amund._flush_dependencies_async", lambda client: None)
        amund.init(api_key=_TEST_KEY, endpoint=f"{_BASE_URL}/api/v1/traces/batch")
        route = respx.post(_OUTCOMES_URL).mock(
            return_value=httpx.Response(200, json={"matched": 1})
        )
        alt_url = "https://override.example.test/amund/api/v1/outcomes/by-key"
        alt_route = respx.post(alt_url).mock(
            return_value=httpx.Response(200, json={"matched": 2})
        )

        res1 = record_outcome_by_key(key_type="ticket", key_value="1", success=True)
        assert res1 == {"matched": 1}
        assert route.call_count == 1
        assert route.calls[0].request.headers["Authorization"] == f"Bearer {_TEST_KEY}"

        res2 = record_outcome_by_key(
            key_type="ticket",
            key_value="2",
            success=True,
            api_key="av_override",  # pragma: allowlist secret
            endpoint="https://override.example.test/amund/v1/traces",
        )
        assert res2 == {"matched": 2}
        assert alt_route.call_count == 1
        assert (
            alt_route.calls[0].request.headers["Authorization"] == "Bearer av_override"
        )

    def test_serialize_outcome_event_supports_camel_case_inputs(self):
        occurred = datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC)
        wire = serialize_outcome_event(
            {
                "keyType": "deal_id",
                "keyValue": "D-9",
                "occurredAt": occurred,
                "eventId": "ev-9",
                "state": {
                    "recordState": "won",
                    "stateOccurredAt": occurred,
                    "sourceEventId": "crm-9",
                    "sourceSequence": 2,
                },
            }
        )
        assert wire == {
            "key_type": "deal_id",
            "key_value": "D-9",
            "source": "sdk_by_key",
            "occurred_at": occurred.isoformat(),
            "event_id": "ev-9",
            "state": {
                "source": "sdk_by_key",
                "record_state": "won",
                "state_occurred_at": occurred.isoformat(),
                "source_event_id": "crm-9",
                "source_sequence": 2,
            },
        }


class TestRecordOutcomeByKeyBatch:
    @respx.mock
    def test_empty_batch_returns_empty_results_with_zero_requests(self, monkeypatch):
        monkeypatch.setenv("AMUND_API_KEY", _TEST_KEY)
        monkeypatch.setenv("AMUND_ENDPOINT", _BASE_URL)
        route = respx.post(_OUTCOMES_URL).mock(
            return_value=httpx.Response(200, json={"results": []})
        )

        result = record_outcome_by_key(events=[])

        assert result == {"results": []}
        assert route.call_count == 0

    @respx.mock
    def test_250_events_chunks_into_100_100_50_and_merges_in_order(self, monkeypatch):
        monkeypatch.setenv("AMUND_API_KEY", _TEST_KEY)
        monkeypatch.setenv("AMUND_ENDPOINT", f"{_BASE_URL}/api/v1/traces/batch")

        observed_sizes: list[int] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            chunk = body["events"]
            observed_sizes.append(len(chunk))
            assert body.get("dry_run") is True
            for ev in chunk:
                assert ev["source"] == "sdk_by_key"
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"key_value": ev["key_value"], "matched": 1} for ev in chunk
                    ]
                },
            )

        route = respx.post(_OUTCOMES_URL).mock(side_effect=_handler)

        events = [
            {
                "key_type": "ticket_id",
                "key_value": f"T-{idx}",
                "success": idx % 2 == 0,
            }
            for idx in range(250)
        ]

        result = record_outcome_by_key(events=events, dry_run=True)

        assert route.call_count == 3
        assert observed_sizes == [100, 100, 50]
        assert result is not None
        assert len(result["results"]) == 250
        assert [r["key_value"] for r in result["results"]] == [
            f"T-{idx}" for idx in range(250)
        ]

    def test_send_helper_rejects_missing_single_and_events(self):
        with pytest.raises(ValueError, match="amund:"):
            send_record_outcomes_by_key(endpoint=_BASE_URL, api_key=_TEST_KEY)


class TestNonInvasiveGuards:
    @respx.mock
    def test_disabled_returns_none_with_no_request(self, monkeypatch):
        monkeypatch.setenv("AMUND_DISABLED", "1")
        monkeypatch.setenv("AMUND_API_KEY", _TEST_KEY)
        monkeypatch.setenv("AMUND_ENDPOINT", _BASE_URL)
        route = respx.post(_OUTCOMES_URL).mock(
            return_value=httpx.Response(200, json={"matched": 1})
        )

        result = record_outcome_by_key(key_type="ticket", key_value="1", success=True)

        assert result is None
        assert route.call_count == 0

    @respx.mock
    def test_missing_api_key_returns_none_with_no_request(self, monkeypatch):
        monkeypatch.setenv("AMUND_ENDPOINT", _BASE_URL)
        route = respx.post(_OUTCOMES_URL).mock(
            return_value=httpx.Response(200, json={"matched": 1})
        )

        result = record_outcome_by_key(key_type="ticket", key_value="1", success=True)

        assert result is None
        assert route.call_count == 0

    @respx.mock
    def test_http_500_returns_none_without_raising(self, monkeypatch):
        monkeypatch.setenv("AMUND_API_KEY", _TEST_KEY)
        monkeypatch.setenv("AMUND_ENDPOINT", _BASE_URL)
        route = respx.post(_OUTCOMES_URL).mock(
            return_value=httpx.Response(500, json={"detail": "internal error"})
        )

        result = record_outcome_by_key(key_type="ticket", key_value="1", success=True)

        assert result is None
        assert route.call_count == 3

    @respx.mock
    def test_network_error_returns_none_without_raising(self, monkeypatch):
        monkeypatch.setenv("AMUND_API_KEY", _TEST_KEY)
        monkeypatch.setenv("AMUND_ENDPOINT", _BASE_URL)
        route = respx.post(_OUTCOMES_URL).mock(
            side_effect=httpx.ConnectError("connection refused")
        )

        result = record_outcome_by_key(key_type="ticket", key_value="1", success=True)

        assert result is None
        assert route.call_count == 3


def _env(monkeypatch):
    monkeypatch.setenv("AMUND_API_KEY", _TEST_KEY)
    monkeypatch.setenv("AMUND_ENDPOINT", _BASE_URL)


class TestRetryAndEventId:
    @respx.mock
    def test_502_then_200_is_one_success_with_same_event_id(self, monkeypatch):
        _env(monkeypatch)
        route = respx.post(_OUTCOMES_URL).mock(
            side_effect=[
                httpx.Response(502, text="bad gateway"),
                httpx.Response(200, json={"matched": 1, "updated": 1}),
            ]
        )

        result = record_outcome_by_key(key_type="order", key_value="9", success=True)

        assert result == {"matched": 1, "updated": 1}
        assert route.call_count == 2
        ids = [json.loads(c.request.content)["event_id"] for c in route.calls]
        assert ids[0] == ids[1]
        assert 0 < len(ids[0]) <= 128

    @respx.mock
    def test_422_not_retried_and_body_is_logged(self, monkeypatch, caplog):
        _env(monkeypatch)
        route = respx.post(_OUTCOMES_URL).mock(
            return_value=httpx.Response(422, json={"detail": "key_type is invalid"})
        )

        with caplog.at_level(logging.WARNING, logger="amund"):
            result = record_outcome_by_key(key_type="x", key_value="9", success=True)

        assert result is None
        assert route.call_count == 1
        assert "422" in caplog.text
        assert "key_type is invalid" in caplog.text

    @respx.mock
    def test_429_with_retry_after_is_retried(self, monkeypatch, _no_retry_sleep):
        _env(monkeypatch)
        route = respx.post(_OUTCOMES_URL).mock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": "1"}, text="slow down"),
                httpx.Response(200, json={"matched": 1}),
            ]
        )

        result = record_outcome_by_key(key_type="order", key_value="9", success=True)

        assert result == {"matched": 1}
        assert route.call_count == 2
        assert _no_retry_sleep and _no_retry_sleep[0] >= 1.0

    @respx.mock
    def test_retry_after_is_capped_and_total_sleep_bounded(
        self, monkeypatch, _no_retry_sleep
    ):
        _env(monkeypatch)
        respx.post(_OUTCOMES_URL).mock(
            return_value=httpx.Response(429, headers={"Retry-After": "600"})
        )

        assert record_outcome_by_key(key_type="o", key_value="1", success=True) is None
        assert sum(_no_retry_sleep) <= 5.0

    @respx.mock
    def test_caller_event_id_is_preserved(self, monkeypatch):
        _env(monkeypatch)
        route = respx.post(_OUTCOMES_URL).mock(
            return_value=httpx.Response(200, json={"matched": 1})
        )

        record_outcome_by_key(
            key_type="order", key_value="9", success=True, event_id="mine-1"
        )

        assert json.loads(route.calls[0].request.content)["event_id"] == "mine-1"

    @respx.mock
    def test_retries_exhausted_returns_none(self, monkeypatch):
        _env(monkeypatch)
        route = respx.post(_OUTCOMES_URL).mock(return_value=httpx.Response(503))

        result = record_outcome_by_key(key_type="order", key_value="9", success=True)

        assert result is None
        assert route.call_count == 3

    @respx.mock
    def test_batch_assigns_ids_before_chunking_and_reports_partial_write(
        self, monkeypatch, caplog
    ):
        _env(monkeypatch)
        events = [
            {"key_type": "t", "key_value": str(i), "success": True} for i in range(150)
        ]
        route = respx.post(_OUTCOMES_URL).mock(
            side_effect=[
                httpx.Response(200, json={"results": [{"ok": True}] * 100}),
                httpx.Response(502),
                httpx.Response(502),
                httpx.Response(502),
            ]
        )

        with caplog.at_level(logging.WARNING, logger="amund"):
            result = record_outcome_by_key(events)

        assert result is None
        assert route.call_count == 4
        second = [json.loads(c.request.content) for c in route.calls[1:]]
        assert second[0] == second[1] == second[2]
        assert all(e["event_id"] for e in second[0]["events"])
        assert "100 of 150 events were already written" in caplog.text
