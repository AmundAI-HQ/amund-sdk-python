"""Tests for opt-in W3C process baggage propagation and ``amund.process_id``."""

from __future__ import annotations

import pytest

import amund
from amund import (
    BAGGAGE_PROCESS_ID_KEY,
    BAGGAGE_RECORD_KEY_PREFIX,
    W3C_BAGGAGE_HEADER,
    W3C_TRACEPARENT_HEADER,
    extract_process_baggage,
    inject_process_baggage,
    inject_traceparent,
)
from amund._internal.attribution import MAX_PROCESS_ID_LEN, clean_process_id
from amund._internal.redaction import RedactionConfig
from amund.otel_provider import get_engine
from amund.propagation import prepare_llm_call
from amund.tracing import _active_trace, _get_last_trace, get_active_trace

_REMOVED_PREFIXES = ("morse.", "morse_ai.")


@pytest.fixture(autouse=True)
def _clean_sdk():
    _active_trace.set(None)
    amund._reset_for_testing()
    yield
    _active_trace.set(None)
    amund._reset_for_testing()


@pytest.fixture
def otel_engine():
    eng = get_engine()
    eng.configure(
        endpoint="http://127.0.0.1:1/api/v1/otlp/v1/traces",
        api_key="av_test",  # pragma: allowlist secret
        sample_rate=1.0,
        schedule_delay_millis=50,
        max_queue_size=4096,
        max_export_batch_size=512,
        max_field_bytes=65536,
        timeout=1.0,
        redaction_config=RedactionConfig.build(enabled=True),
        capture_for_tests=True,
    )
    try:
        yield eng
    finally:
        eng.reset_for_testing()


def _root_span_attrs(eng, trace_id_hex: str) -> dict:
    eng.flush()
    tid = int(trace_id_hex, 16)
    spans = [s for s in eng.recorder.spans if s.context.trace_id == tid]
    assert spans
    root = next(s for s in spans if "amund.agent" in dict(s.attributes))
    return dict(root.attributes)


class TestBaggageExportsAndConstants:
    def test_exports_and_constants_are_amund_only(self):
        for symbol in (
            "W3C_BAGGAGE_HEADER",
            "BAGGAGE_PROCESS_ID_KEY",
            "BAGGAGE_RECORD_KEY_PREFIX",
            "inject_process_baggage",
            "extract_process_baggage",
            "set_process_id",
        ):
            assert symbol in amund.__all__
            assert hasattr(amund, symbol)

        assert W3C_BAGGAGE_HEADER == "baggage"
        assert BAGGAGE_PROCESS_ID_KEY == "amund.process_id"
        assert BAGGAGE_RECORD_KEY_PREFIX == "amund.record_key."


class TestInjectAndExtractBaggage:
    def test_round_trip_with_special_characters(self):
        headers: dict[str, str] = {}
        special_pid = "proc/2026 a=b;c,d"
        special_ticket = "ZD 4812/sub=1;x,y"
        special_order = "ORD/99 = ok"

        returned = inject_process_baggage(
            headers,
            process_id=special_pid,
            record_keys={
                "zendesk_ticket": special_ticket,
                "order_id": special_order,
            },
        )

        assert returned is headers
        assert W3C_BAGGAGE_HEADER in headers
        raw_baggage = headers[W3C_BAGGAGE_HEADER]
        assert "amund.process_id=" in raw_baggage
        assert "amund.record_key.zendesk_ticket=" in raw_baggage
        assert "amund.record_key.order_id=" in raw_baggage

        extracted = extract_process_baggage(headers, apply=False)
        assert extracted == {
            "process_id": special_pid,
            "record_keys": {
                "zendesk_ticket": special_ticket,
                "order_id": special_order,
            },
        }

    def test_preserves_unrelated_baggage_members_and_properties(self):
        headers: dict[str, str] = {
            "Baggage": (
                "tenant=acme;env=prod;region=us, "
                "amund.process_id=old-proc, "
                "feature_flag=beta;tier=1"
            )
        }

        inject_process_baggage(
            headers,
            process_id="new-proc",
            record_keys={"order_id": "ORD-1"},
        )

        # Case-insensitive Baggage key is normalized to lowercase "baggage".
        assert "Baggage" not in headers
        assert W3C_BAGGAGE_HEADER in headers

        members = headers[W3C_BAGGAGE_HEADER].split(",")
        assert "tenant=acme;env=prod;region=us" in members
        assert "feature_flag=beta;tier=1" in members
        assert "amund.process_id=new-proc" in members
        assert "amund.process_id=old-proc" not in members
        assert "amund.record_key.order_id=ORD-1" in members

        extracted = extract_process_baggage(headers, apply=False)
        assert extracted == {
            "process_id": "new-proc",
            "record_keys": {"order_id": "ORD-1"},
        }

    def test_extract_strips_properties_on_amund_members(self):
        headers = {
            "Baggage": (
                "amund.process_id=proc-7;ttl=60, amund.record_key.ticket=TK-5;src=gw"
            )
        }
        assert extract_process_baggage(headers, apply=False) == {
            "process_id": "proc-7",
            "record_keys": {"ticket": "TK-5"},
        }

    def test_fallback_to_active_trace_and_explicit_empty_suppression(self):
        with amund.run(
            "triage-bot",
            process_id="proc-active-1",
            record_keys={"zendesk_ticket": "4812", "order_id": 99},
        ):
            headers_full: dict[str, str] = {}
            inject_process_baggage(headers_full)
            assert extract_process_baggage(headers_full, apply=False) == {
                "process_id": "proc-active-1",
                "record_keys": {"zendesk_ticket": "4812", "order_id": "99"},
            }

            # Explicit record_keys={} suppresses active trace record_keys.
            headers_pid_only: dict[str, str] = {}
            inject_process_baggage(headers_pid_only, record_keys={})
            assert extract_process_baggage(headers_pid_only, apply=False) == {
                "process_id": "proc-active-1",
                "record_keys": {},
            }

    def test_noop_when_empty(self):
        headers: dict[str, str] = {"X-Custom": "keep"}
        returned = inject_process_baggage(headers)
        assert returned is headers
        assert headers == {"X-Custom": "keep"}
        assert W3C_BAGGAGE_HEADER not in headers

        with amund.run("empty-bot"):
            headers2: dict[str, str] = {"Baggage": "tenant=acme"}
            inject_process_baggage(headers2)
            assert headers2 == {"Baggage": "tenant=acme"}

    @pytest.mark.parametrize(
        "headers",
        [
            None,
            {},
            {"X-Other": "1"},
            {"baggage": ""},
            {"baggage": "tenant=acme, env=prod;tier=1"},
            {"baggage": "malformed-without-equals, =empty-key"},
            "tenant=acme",
        ],
    )
    def test_extract_returns_none_when_missing_or_unrelated(self, headers):
        assert extract_process_baggage(headers, apply=False) is None

    def test_ignores_legacy_morse_keys(self):
        legacy_only = {"baggage": "morse.process_id=old-1, morse.record_key.ticket=999"}
        assert extract_process_baggage(legacy_only, apply=False) is None

        mixed = {
            "baggage": (
                "morse.process_id=old-1, "
                "morse.record_key.legacy=999, "
                "amund.process_id=new-1, "
                "amund.record_key.ticket=4812"
            )
        }
        assert extract_process_baggage(mixed, apply=False) == {
            "process_id": "new-1",
            "record_keys": {"ticket": "4812"},
        }


class TestPrivacySafeInvariant:
    def test_traceparent_and_prepare_llm_call_never_attach_baggage(self):
        with amund.run(
            "sender-bot",
            process_id="proc-secret-42",
            record_keys={"zendesk_ticket": "4812", "customer_account": "ACCT-9"},
        ):
            headers: dict[str, str] = {}
            inject_traceparent(headers)
            assert W3C_TRACEPARENT_HEADER in headers
            assert all(k.lower() != W3C_BAGGAGE_HEADER for k in headers)

            req_kwargs, minted_span_id = prepare_llm_call({}, own_span=True)
            assert minted_span_id is not None
            extra = req_kwargs["extra_headers"]
            assert W3C_TRACEPARENT_HEADER in extra
            assert all(k.lower() != W3C_BAGGAGE_HEADER for k in extra)


class TestReceivingRunAndOtlpExport:
    def test_extract_inside_receiving_run_stamps_otlp_root_span(self, otel_engine):
        outbound_headers: dict[str, str] = {}
        with amund.run(
            "intake-bot",
            process_id="proc-order-88",
            record_keys={"zendesk_ticket": "4812", "order_id": 77},
        ):
            inject_process_baggage(outbound_headers)

        with amund.run("reply-bot") as recv_run:
            extracted = extract_process_baggage(outbound_headers)
            assert extracted == {
                "process_id": "proc-order-88",
                "record_keys": {"zendesk_ticket": "4812", "order_id": "77"},
            }
            active = get_active_trace()
            assert active is not None
            assert active.process_id == "proc-order-88"
            assert active.record_keys == {
                "zendesk_ticket": "4812",
                "order_id": "77",
            }

        last_trace = _get_last_trace()
        assert last_trace is not None
        assert last_trace["trace"]["process_id"] == "proc-order-88"
        assert last_trace["trace"]["record_keys"] == {
            "zendesk_ticket": "4812",
            "order_id": "77",
        }

        attrs = _root_span_attrs(otel_engine, recv_run.trace_id)
        assert attrs["amund.process_id"] == "proc-order-88"
        assert attrs["amund.record_key.zendesk_ticket"] == "4812"
        assert attrs["amund.record_key.order_id"] == "77"
        assert not [k for k in attrs if k.startswith(_REMOVED_PREFIXES)]

    def test_apply_false_parses_without_mutating_active_trace(self, otel_engine):
        incoming = {
            "baggage": (
                "amund.process_id=proc-incoming, amund.record_key.ticket=TK-900"
            )
        }

        with amund.run("observer-bot") as run_ctx:
            parsed = extract_process_baggage(incoming, apply=False)
            assert parsed == {
                "process_id": "proc-incoming",
                "record_keys": {"ticket": "TK-900"},
            }
            active = get_active_trace()
            assert active is not None
            assert active.process_id is None
            assert active.record_keys == {}

        attrs = _root_span_attrs(otel_engine, run_ctx.trace_id)
        assert "amund.process_id" not in attrs
        assert "amund.record_key.ticket" not in attrs

    def test_set_process_id_and_truncation(self, otel_engine):
        # Outside a trace is a safe no-op.
        amund.set_process_id("ignored-outside")

        long_pid = "p" * (MAX_PROCESS_ID_LEN + 25)
        assert len(clean_process_id(long_pid) or "") == MAX_PROCESS_ID_LEN
        assert clean_process_id("   ") is None
        assert clean_process_id(True) is None
        assert clean_process_id(12345) == "12345"

        with amund.run("worker-bot") as run_ctx:
            amund.set_process_id(f"  {long_pid}  ")

        attrs = _root_span_attrs(otel_engine, run_ctx.trace_id)
        assert attrs["amund.process_id"] == "p" * MAX_PROCESS_ID_LEN
        assert not [k for k in attrs if k.startswith(_REMOVED_PREFIXES)]
