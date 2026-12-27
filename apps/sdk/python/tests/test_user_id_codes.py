"""An email or phone used as a user ID is sent as a code. Shared with TypeScript."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from amund import otel_provider
from amund._internal.redaction import RedactionConfig

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "user_id_code_cases.json").read_text()
)


def _sent(value, attr="amund.user_id", **config):
    memory = InMemorySpanExporter()
    provider = TracerProvider()
    exporter = otel_provider._RedactingSpanExporter(
        memory, RedactionConfig.build(**config)
    )
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    provider.get_tracer("t").start_span("run", attributes={attr: value}).end()
    return memory.get_finished_spans()[0].attributes[attr]


def _code(value):
    return "amund-uid:v1:" + hashlib.sha256(value.strip().encode()).hexdigest()


@pytest.mark.parametrize("value", CASES["code"])
def test_an_email_or_phone_is_sent_as_a_code(value):
    assert _sent(value) == _code(value)
    assert _sent(_code(value)) == _code(value)


@pytest.mark.parametrize("value", CASES["sent_as_is"])
def test_any_other_id_is_sent_as_is(value):
    assert _sent(value) == value


@pytest.mark.parametrize(("value", "tag"), CASES["marker"].items())
def test_a_card_or_ssn_keeps_its_marker(value, tag):
    assert f"[REDACTED:{tag}]" in _sent(value)


def test_a_secret_and_a_custom_pattern_keep_their_marker():
    token = "ghp_" + "a1B2" * 9  # fabricated
    assert _sent(token) == "[REDACTED:api_key]"
    assert _sent("MRN-77", extra_patterns=[r"MRN-\d+"]) == "[REDACTED:custom]"


def test_an_email_anywhere_else_is_still_removed():
    assert _sent("a@b.com", attr="amund.thread_id") == "[REDACTED:email]"
