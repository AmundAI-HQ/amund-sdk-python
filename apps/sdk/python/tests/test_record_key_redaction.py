"""Record keys keep order numbers. Cases are shared with TypeScript."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from amund import otel_provider
from amund._internal import redaction
from amund._internal.redaction import RedactionConfig, redact_event

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "record_key_redaction_cases.json").read_text()
)
KEY = "amund.record_key.order_id"


@pytest.fixture(autouse=True)
def _fresh_warnings():
    redaction._warned_record_key_types.clear()
    yield
    redaction._warned_record_key_types.clear()


def _sent(attrs, config=None):
    memory = InMemorySpanExporter()
    provider = TracerProvider()
    exporter = otel_provider._RedactingSpanExporter(
        memory, config or RedactionConfig.build()
    )
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    provider.get_tracer("t").start_span("run", attributes=attrs).end()
    return dict(memory.get_finished_spans()[0].attributes)


@pytest.mark.parametrize("value", CASES["sent_as_is"])
def test_an_order_number_is_sent_as_is(value):
    assert _sent({KEY: value}) == {KEY: value}


@pytest.mark.parametrize(("value", "tag"), CASES["changed"].items())
def test_everything_else_is_still_removed(value, tag):
    assert f"[REDACTED:{tag}]" in _sent({KEY: value})[KEY]


def test_a_secret_and_a_custom_pattern_are_still_removed():
    config = RedactionConfig.build(extra_patterns=[r"^41\d{8}$"])
    token = "ghp_" + "a1B2" * 9  # fabricated
    assert token not in _sent({KEY: token})[KEY]
    assert _sent({KEY: "4155552671"}, config)[KEY] == "[REDACTED:custom]"


@pytest.mark.parametrize("attr", ["amund.input", "amund.user_id", "amund.process_id"])
def test_the_same_number_elsewhere_is_still_removed(attr):
    assert _sent({attr: "4155552671"})[attr] == "[REDACTED:phone]"


def test_a_long_number_elsewhere_still_gets_the_plain_card_check():
    assert _sent({"amund.input": "5712345678903"}) == {
        "amund.input": "[REDACTED:credit_card]"
    }


def test_the_json_transport_uses_the_same_rules():
    keys = {v: v for v in (*CASES["sent_as_is"], *CASES["changed"])}
    trace = {"record_keys": {**keys, "n": 7}, "outcome": "call 4155552671"}
    event = {"traces": [{"trace": trace, "spans": []}, {"trace": {"agent": "a"}}]}
    sent = redact_event(event, RedactionConfig.build())["traces"][0]["trace"]
    assert sent["outcome"] == "call [REDACTED:phone]"
    assert sent["record_keys"].pop("n") == 7
    assert sent["record_keys"] == {v: _sent({KEY: v})[KEY] for v in keys}


def test_it_warns_once_per_key_type_without_the_value(caplog):
    with caplog.at_level(logging.WARNING, logger="amund"):
        for _ in range(2):
            _sent({KEY: "a@b.com"})
        _sent({KEY: "4155552671"})
    assert len(caplog.records) == 1
    assert "order_id" in caplog.text and "a@b.com" not in caplog.text
