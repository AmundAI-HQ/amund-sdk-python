"""Shared test fixtures for SDK tests."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

# Ensure src is on path for imports
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))


@pytest.fixture(autouse=True)
def _no_ambient_amund_env(monkeypatch):
    """Drop any ``AMUND_*`` variables inherited from the developer's shell.

    A stray ``AMUND_API_KEY`` or ``AMUND_ENDPOINT`` in the environment would
    otherwise leak into every test that does not set or clear it itself.
    """
    for name in [k for k in os.environ if k.startswith("AMUND_")]:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _dead_default_endpoint(request, monkeypatch, _no_ambient_amund_env):
    """Point every test at a dead local endpoint unless it sets its own.

    Without this, a bare `init()` with a fake key resolves to the production default
    and the abandoned OTLP exporter threads (see
    `_OtelEngine.reset_for_testing`) keep POSTing fake-key spans to prod.
    Tests that assert on the default endpoint opt out with
    `@pytest.mark.real_default_endpoint`; those keep the prod URL but lose
    `init()`'s dependency-scan POST, the one request they would otherwise make.

    Depends on ``_no_ambient_amund_env`` so that fixture runs first; after this
    one, it would delete the endpoint set here.
    """
    if request.node.get_closest_marker("real_default_endpoint") is None:
        monkeypatch.setenv("AMUND_ENDPOINT", "http://localhost:0")
    else:
        monkeypatch.delenv("AMUND_ENDPOINT", raising=False)
        monkeypatch.setattr("amund._flush_dependencies_async", lambda client: None)


@pytest.fixture
def anthropic_response():
    """Mock Anthropic Message response with usage data."""
    return SimpleNamespace(
        id="msg_test123",
        model="claude-sonnet-4-6-20260217",
        stop_reason="end_turn",
        usage=SimpleNamespace(
            input_tokens=1200,
            output_tokens=350,
            cache_creation_input_tokens=None,
            cache_read_input_tokens=None,
        ),
    )


@pytest.fixture
def anthropic_cached_response():
    """Mock Anthropic response with cache usage."""
    return SimpleNamespace(
        id="msg_test456",
        model="claude-sonnet-4-6-20260217",
        usage=SimpleNamespace(
            input_tokens=200,
            output_tokens=350,
            cache_creation_input_tokens=500,
            cache_read_input_tokens=300,
        ),
    )


@pytest.fixture
def openai_chat_response():
    """Mock OpenAI Chat Completions response."""
    return SimpleNamespace(
        id="chatcmpl-test789",
        model="gpt-4.1-2025-04-14",
        usage=SimpleNamespace(
            prompt_tokens=800,
            completion_tokens=200,
            total_tokens=1000,
            prompt_tokens_details=SimpleNamespace(cached_tokens=0),
            completion_tokens_details=SimpleNamespace(reasoning_tokens=0),
        ),
    )


@pytest.fixture
def openai_responses_api():
    """Mock OpenAI Responses API response (different field names)."""
    return SimpleNamespace(
        id="resp_test101",
        model="gpt-4.1",
        usage=SimpleNamespace(
            input_tokens=800,
            output_tokens=200,
            total_tokens=1000,
            input_tokens_details=SimpleNamespace(cached_tokens=100),
            output_tokens_details=SimpleNamespace(reasoning_tokens=0),
        ),
    )


@pytest.fixture
def legacy_identity(monkeypatch):
    """AID-09: pre-v2 naming and span shape (AMUND_AGENT_IDENTITY=legacy).

    Used by tests that pin the old "every chain is an agent span" shape.
    """
    monkeypatch.setenv("AMUND_AGENT_IDENTITY", "legacy")


@pytest.fixture
def wire():
    """The real OTLP pipeline, answered in memory; ``wire.spans`` is what was sent.

    The batch delay is a minute, so a span that shows up without
    ``wire.flush()`` was flushed by the SDK itself.
    """
    from amund.otel_provider import get_engine
    from tests._otlp_stub import OtlpWire

    engine = get_engine()
    engine.configure(
        endpoint="http://localhost:0/api/v1/otlp/v1/traces",
        api_key="test",  # pragma: allowlist secret
        sample_rate=1.0,
        schedule_delay_millis=60_000,
        max_queue_size=4096,
        max_export_batch_size=512,
        max_field_bytes=65536,
        timeout=1.0,
        redaction_config=None,
    )
    stub = OtlpWire()
    stub.attach(engine.exporter._inner)
    stub.flush = engine.flush
    try:
        yield stub
    finally:
        engine.reset_for_testing()
