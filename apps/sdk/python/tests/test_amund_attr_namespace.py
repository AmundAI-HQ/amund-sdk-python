"""Every OTLP attribute the SDK emits is under ``amund.*``.

Since 0.9.1 the span/resource keys are emitted as ``amund.<suffix>`` only, and
since 0.10.0 the resource inputs (framework, source, app) are ``amund`` names
too. The old-to-new table lives in the CHANGELOG (0.9.1 and 0.10.0 entries).
"""

from __future__ import annotations

import uuid

import pytest

import amund
from amund._internal.redaction import RedactionConfig
from amund.otel_provider import emit_trace_entry, get_engine

# Pre-rename namespaces. Kept here (and only here) so their absence stays
# pinned by a test.
_REMOVED_NAMESPACES = ("morse.", "morse_ai.")

EXPECTED_KEYS = {
    "amund.span_type",
    "amund.cost_usd",
    "amund.input_data",
    "amund.output_data",
    "amund.context_segments",
    "amund.metadata.topic",
    "amund.agent",
    "amund.agent_version",
    "amund.identity_source",
    "amund.app",
    "amund.thread_id",
    "amund.user_id",
    "amund.user_metadata",
    "amund.outcome.success",
    "amund.outcome.label",
    "amund.record_key.order_id",
    "amund.framework",
    "amund.source",
    "amund.prompt.name",
    "amund.prompt.version",
    "amund.prompt.link_source",
    "amund.exception_type",
    "amund.error_message",
}


def _removed(keys) -> list[str]:
    return [k for k in keys if k.startswith(_REMOVED_NAMESPACES)]


@pytest.fixture
def engine():
    eng = get_engine()
    eng.configure(
        endpoint="http://127.0.0.1:1/api/v1/otlp/v1/traces",  # never dialed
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


def _entry(trace_id: str) -> dict:
    span = {
        "span_id": uuid.uuid4().hex,
        "trace_id": trace_id,
        "parent_span_id": None,
        "type": "llm",
        "name": "root",
        "status": "failed",
        "started_at": "2026-01-01T00:00:00+00:00",
        "ended_at": "2026-01-01T00:00:01+00:00",
        "duration_ms": 1000,
        "cost_usd": 0.5,
        "input_data": "in",
        "output_data": "out",
        "context_segments": [{"kind": "system", "text": "s"}],
        "metadata": {"topic": "t"},
        "exception_type": "ValueError",
        "error_message": "boom",
    }
    return {
        "trace": {
            "trace_id": trace_id,
            "agent": "a1",
            "agent_version": "1.2.3",
            "status": "failed",
            "started_at": "2026-01-01T00:00:00+00:00",
            "metadata": {"identity_source": "explicit", "amund_app": "app1"},
            "thread_id": "th",
            "user_id": "u1",
            "user_metadata": {"plan": "pro"},
            "success": True,
            "outcome": "qualified",
            "record_keys": {"order_id": "5"},
        },
        "spans": [span],
        "resource": {"amund.framework": "fw", "amund.source": "src"},
        "prompts": [],
    }


def _root_attrs(engine, trace_id: str) -> dict:
    engine.flush()
    tid = int(trace_id, 16)
    spans = [s for s in engine.recorder.spans if s.context.trace_id == tid]
    assert spans
    return dict(spans[0].attributes)


def test_exact_amund_keys_and_no_removed_keys(engine):
    trace_id = uuid.uuid4().hex
    entry = _entry(trace_id)
    emit_trace_entry(entry)
    attrs = _root_attrs(engine, trace_id)
    # prompt attrs ride a prompt ref; covered separately below.
    expected = {k for k in EXPECTED_KEYS if not k.startswith("amund.prompt.")}
    got = {k for k in attrs if k.startswith("amund.")}
    assert got == expected
    assert not _removed(attrs)
    assert attrs["amund.outcome.success"] is True
    assert attrs["amund.agent"] == "a1"
    assert attrs["amund.app"] == "app1"
    assert attrs["amund.record_key.order_id"] == "5"


def test_prompt_keys_are_amund(engine):
    with amund.run("agent") as r:
        amund.set_prompt("triage", version=3)
    attrs = _root_attrs(engine, r.trace_id)
    assert attrs["amund.prompt.name"] == "triage"
    assert attrs["amund.prompt.version"] == 3
    assert not _removed(attrs)


def test_resource_attrs_are_amund(monkeypatch, engine):
    monkeypatch.setenv("OTEL_SERVICE_NAME", "proc")
    from amund import __version__

    eng = get_engine()
    eng.reset_for_testing()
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
    with amund.run("agent") as r:
        pass
    eng.flush()
    tid = int(r.trace_id, 16)
    root = next(s for s in eng.recorder.spans if s.context.trace_id == tid)
    res = dict(root.resource.attributes)
    assert res["amund.sdk.version"] == __version__
    assert res["amund.process.service_name"] == "proc"
    assert not _removed(res)


def test_batched_export_keeps_namespace(engine):
    """Several traces through the batch processor all carry amund.* only."""
    ids = [uuid.uuid4().hex for _ in range(5)]
    for tid in ids:
        emit_trace_entry(_entry(tid))
    engine.flush()
    spans = [s for s in engine.recorder.spans if f"{s.context.trace_id:032x}" in ids]
    assert len(spans) == 5
    for s in spans:
        assert "amund.agent" in s.attributes
        assert not _removed(s.attributes)
