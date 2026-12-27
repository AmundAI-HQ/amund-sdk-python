"""The JSON send path redacts trace-level IDs the way the OTLP exporter does."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import amund
from amund import otel_provider, tracing
from amund._internal import redaction
from amund._internal.redaction import RedactionConfig, redact_event
from amund.transport import BatchTransport

FIXTURES = Path(__file__).parent / "fixtures"
USER_IDS = json.loads((FIXTURES / "user_id_code_cases.json").read_text())
RECORD_KEYS = json.loads((FIXTURES / "record_key_redaction_cases.json").read_text())
AADHAAR = "234567890124"  # fabricated, valid check digit


def _code(value):
    return "amund-uid:v1:" + hashlib.sha256(value.encode()).hexdigest()


VALUES = [
    *USER_IDS["code"],
    *USER_IDS["sent_as_is"],
    *USER_IDS["marker"],
    *RECORD_KEYS["sent_as_is"],
    *RECORD_KEYS["changed"],
    AADHAAR,
    "ABCPE1234F",  # PAN format, fabricated
    _code("a@b.com"),
    "ghp_" + "a1B2" * 9,  # fabricated
    '{"credentials": {"a": "b"}}',
]


@pytest.fixture(autouse=True)
def _fresh_warnings():
    redaction._warned_record_key_types.clear()
    yield
    redaction._warned_record_key_types.clear()


def _ids(value):
    return {
        "user_id": value,
        "thread_id": value,
        "process_id": value,
        "user_metadata": {"note": value, value: "x"},
        "record_keys": {"order_id": value},
    }


def _as_json(ids, **config):
    event = {"traces": [{"trace": dict(ids), "spans": []}]}
    return redact_event(event, RedactionConfig.build(**config))["traces"][0]["trace"]


def _as_otlp(ids, **config):
    """The same IDs through the real exporter, in the JSON path's field names."""
    memory = InMemorySpanExporter()
    provider = TracerProvider()
    exporter = otel_provider._RedactingSpanExporter(
        memory, RedactionConfig.build(**config)
    )
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    attrs = {
        "amund.user_id": str(ids["user_id"]),
        "amund.thread_id": str(ids["thread_id"]),
        "amund.process_id": str(ids["process_id"]),
        "amund.user_metadata": json.dumps(ids["user_metadata"]),
        "amund.record_key.order_id": ids["record_keys"]["order_id"],
    }
    provider.get_tracer("t").start_span("run", attributes=attrs).end()
    sent = memory.get_finished_spans()[0].attributes
    return {
        "user_id": sent["amund.user_id"],
        "thread_id": sent["amund.thread_id"],
        "process_id": sent["amund.process_id"],
        "user_metadata": json.loads(sent["amund.user_metadata"]),
        "record_keys": {"order_id": sent["amund.record_key.order_id"]},
    }


@pytest.mark.parametrize("value", VALUES)
def test_every_id_field_is_sent_as_the_exporter_sends_it(value):
    assert _as_json(_ids(value)) == _as_otlp(_ids(value))


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({"enabled": False, "extra_patterns": [r"MRN-\d+"]}, "[REDACTED:custom]"),
        ({"enabled": False}, "MRN-77"),
    ],
)
def test_it_agrees_with_the_exporter_when_built_ins_are_off(config, expected):
    sent = _as_json(_ids("MRN-77"), **config)
    assert sent == _as_otlp(_ids("MRN-77"), **config)
    assert sent["user_id"] == expected


def test_a_pattern_that_breaks_json_still_redacts_names_and_values():
    sent = _as_json(_ids("MRN-77"), extra_patterns=[r'MRN-\d+"?'])
    assert sent["user_metadata"] == {
        "note": "[REDACTED:custom]",
        "[REDACTED:custom]": "x",
    }


def test_an_email_after_a_line_break_is_removed_from_user_metadata():
    sent = _as_json({"user_metadata": {"note": "é\na@b.com"}})
    assert sent == {"user_metadata": {"note": "é\n[REDACTED:email]"}}


def test_an_id_passed_as_a_number_is_redacted_and_a_harmless_one_stays_a_number():
    sent = _as_json({"user_id": 4155552671, "thread_id": 42})
    assert sent == {"user_id": _code("4155552671"), "thread_id": 42}


def test_the_callers_event_is_not_changed():
    ids = _ids("a@b.com")
    _as_json(ids)
    assert ids == _ids("a@b.com")


def test_it_warns_once_when_redaction_changes_a_record_key(caplog):
    with caplog.at_level(logging.WARNING, logger="amund"):
        for _ in range(2):
            _as_json(_ids("a@b.com"))
    assert len(caplog.records) == 1
    assert "order_id" in caplog.text and "a@b.com" not in caplog.text


def test_a_waiting_run_sends_redacted_ids_in_both_messages(monkeypatch):
    monkeypatch.setenv("AMUND_LEGACY_TRANSPORT", "1")
    transport = BatchTransport(
        api_key="av_test",  # pragma: allowlist secret
        endpoint="http://127.0.0.1:1",
        redaction_config=RedactionConfig.build(),
    )
    queued = []
    monkeypatch.setattr(transport, "_ensure_own_thread", lambda: None)
    monkeypatch.setattr(transport._queue, "put", lambda e: queued.append(e) or True)
    monkeypatch.setattr(tracing, "_transport", transport)
    with amund.run("json", user_id="a@b.com", thread_id="a@b.com"):
        amund.mark_waiting("human")
    traces = [e["traces"][0]["trace"] for e in queued]
    assert len(traces) == 2
    for trace in traces:
        assert trace["user_id"] == _code("a@b.com")
        assert trace["thread_id"] == "[REDACTED:email]"
