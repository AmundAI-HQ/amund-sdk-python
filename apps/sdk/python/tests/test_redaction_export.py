"""What redaction does to a span on its way out (amund-agile#324).

The shared tables check single strings. These go through the exporter, where a payload
is JSON text and an id is matched on later.
"""

from __future__ import annotations

import json
import time

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from amund._internal.redaction import RedactionConfig, quote_markers
from amund.mcp_capture import _serialize_redacted
from amund.otel_provider import _RedactingSpanExporter

AADHAAR = "234123451235"  # made up, passes the checksum
PAN = "ABCPE1234F"


def _export(**attributes: str) -> dict:
    inner = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(
        SimpleSpanProcessor(_RedactingSpanExporter(inner, RedactionConfig.build()))
    )
    provider.get_tracer("t").start_span("s", attributes=attributes).end()
    return dict(inner.get_finished_spans()[0].attributes)


@pytest.mark.parametrize(
    ("number", "marker"),
    [
        (int(AADHAAR), "[REDACTED:aadhaar]"),
        (4155552671, "[REDACTED:phone]"),
        (4111111111111111, "[REDACTED:credit_card]"),
    ],
)
def test_a_redacted_number_keeps_the_payload_readable(number: int, marker: str) -> None:
    payload = {
        "order": number,
        "a@b.com": 1,
        "text": f"aadhaar {AADHAAR}",
        "password": "hunter2",  # pragma: allowlist secret
        "n": 2**60 + 1,
    }
    for extra in ({}, {"credentials": {"user": "u"}}):
        out = json.loads(_export(x=json.dumps(payload | extra))["x"])
        assert out["order"] == marker
        assert "a@b.com" not in out
        assert out["n"] == 2**60 + 1
        assert out["text"] == "aadhaar [REDACTED:aadhaar]"
        assert "hunter2" not in json.dumps(out)

    text, _ = _serialize_redacted(
        payload, redaction_config=RedactionConfig.build(), max_bytes=4096
    )
    assert json.loads(text)["order"] == marker


def test_a_long_cut_off_payload_is_quick() -> None:
    cut = '{"n": 4155552671, "a": "' + '\\"k\\":' * 10_000
    start = time.perf_counter()
    assert quote_markers(cut.replace("4155552671", "[REDACTED:phone]")).startswith(
        '{"n": [REDACTED:phone]'
    )
    assert time.perf_counter() - start < 2  # took over a minute when quadratic


def test_text_that_cannot_be_repaired_stays_redacted() -> None:
    cut = f'{{"a": {AADHAAR}, "b": "cut off'
    assert _export(x=cut)["x"] == cut.replace(AADHAAR, "[REDACTED:aadhaar]")


@pytest.mark.parametrize("value", [AADHAAR, PAN])
def test_ids_that_are_matched_on_stay_whole(value: str) -> None:
    ids = {
        "amund.record_key.order_id": value,
        "amund.thread_id": value,
        "amund.user_id": value,
        "amund.process_id": value,
        "amund.user_metadata": json.dumps({"customer_id": value}),
    }
    assert _export(**ids) == ids
    assert value not in _export(**{"amund.outcome.label": f"id {value}"}).values()
    # Everything else still applies to them.
    assert (
        _export(**{"amund.process_id": "a@b.com"})["amund.process_id"]
        == "[REDACTED:email]"
    )
