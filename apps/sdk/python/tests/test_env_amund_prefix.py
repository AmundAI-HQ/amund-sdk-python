"""AMUND_* env vars only (0.10.0).

Every SDK setting is read as ``AMUND_<NAME>``. The pre-rename prefix was a
fallback through 0.9.x and is not read from 0.10.0 on.
"""

from __future__ import annotations

import pytest

from amund import infra_capture, propagation, queue_capture
from amund._internal import agent_name, env

# The prefix 0.9.x still read as a fallback. Kept here (and only here) so its
# removal stays pinned by a test.
_REMOVED_PREFIX = "MORSE_"

# Every setting the SDK reads, by suffix. Kept in sync with env.py's docstring.
_ALL_SUFFIXES = [
    "API_KEY",
    "ENDPOINT",
    "FLUSH_INTERVAL_SECONDS",
    "DISABLED",
    "SDK_DEBUG",
    "SDK_DISABLE_TELEMETRY",
    "DISABLE_AUTO_DETECT",
    "INTERNAL_SOURCE",
    "GIT_REVISION",
    "SAMPLE_RATE",
    "MAX_FIELD_BYTES",
    "MAX_QUEUE_SIZE",
    "MAX_BATCH_SIZE",
    "LEGACY_TRANSPORT",
    "AGENT_IDENTITY",
    "PROPAGATE_TRACE_CONTEXT",
    "CAPTURE_INFRA",
    "CAPTURE_DB",
    "CAPTURE_HTTP",
    "CAPTURE_HTTP_PATHS",
    "CAPTURE_HTTP_URLS",
    "CAPTURE_HTTP_EXCLUDE_HOSTS",
    "CAPTURE_QUEUE",
    "CAPTURE_QUEUE_CONSUMER",
]


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for suffix in _ALL_SUFFIXES:
        monkeypatch.delenv("AMUND_" + suffix, raising=False)
        monkeypatch.delenv(_REMOVED_PREFIX + suffix, raising=False)


@pytest.mark.parametrize("suffix", _ALL_SUFFIXES)
def test_amund_name_is_read(monkeypatch, suffix):
    monkeypatch.setenv("AMUND_" + suffix, "new-value")
    assert env.get(suffix) == "new-value"


@pytest.mark.parametrize("suffix", _ALL_SUFFIXES)
def test_removed_prefix_is_not_read(monkeypatch, suffix):
    monkeypatch.setenv(_REMOVED_PREFIX + suffix, "old-value")
    assert env.get(suffix) == ""


def test_removed_prefix_key_does_not_enable_the_sdk(monkeypatch):
    old_key = "old-key"  # pragma: allowlist secret
    monkeypatch.setenv(_REMOVED_PREFIX + "API_KEY", old_key)
    assert env.get_api_key() is None


def test_name_may_be_given_with_prefix_or_bare(monkeypatch):
    monkeypatch.setenv("AMUND_API_KEY", "new")
    assert env.get("API_KEY") == env.get("AMUND_API_KEY") == "new"


def test_blank_value_counts_as_unset(monkeypatch):
    monkeypatch.setenv("AMUND_API_KEY", "   ")
    assert env.get_api_key() is None
    assert env.get("API_KEY", "fallback") == "fallback"


def test_unset_everywhere_returns_default():
    assert env.get("API_KEY") == ""
    assert env.get("API_KEY", "fallback") == "fallback"
    assert env.get_api_key() is None


# --- the typed helpers in env.py -------------------------------------------


def test_typed_helpers_read_amund(monkeypatch):
    monkeypatch.setenv("AMUND_API_KEY", "new-key")  # pragma: allowlist secret
    monkeypatch.setenv("AMUND_ENDPOINT", "https://new.example")
    monkeypatch.setenv("AMUND_FLUSH_INTERVAL_SECONDS", "7")
    monkeypatch.setenv("AMUND_MAX_FIELD_BYTES", "200")
    assert env.get_api_key() == "new-key"
    assert env.get_endpoint() == "https://new.example/api/v1/traces/batch"
    assert env.get_flush_interval() == 7.0
    assert env.get_max_field_bytes() == 200


def test_boolean_flags_read_amund(monkeypatch):
    monkeypatch.setenv("AMUND_DISABLED", "1")
    assert env.is_disabled() is True
    monkeypatch.setenv("AMUND_DISABLED", "0")
    assert env.is_disabled() is False


def test_internal_source_reads_amund(monkeypatch):
    monkeypatch.setenv("AMUND_INTERNAL_SOURCE", "investigator")
    assert env.get_internal_source() == "investigator"


def test_git_revision_reads_amund(monkeypatch):
    for var in env._GIT_REVISION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GITHUB_SHA", "from-ci")
    monkeypatch.setenv(_REMOVED_PREFIX + "GIT_REVISION", "old-sha")
    assert env.get_git_revision() == "from-ci"
    monkeypatch.setenv("AMUND_GIT_REVISION", "new-sha")
    assert env.get_git_revision() == "new-sha"


# --- reads that live outside env.py go through env.get too -----------------


def test_agent_identity_reads_amund(monkeypatch):
    monkeypatch.setenv("AMUND_AGENT_IDENTITY", "legacy")
    assert agent_name.identity_legacy() is True
    monkeypatch.setenv("AMUND_AGENT_IDENTITY", "v2")
    assert agent_name.identity_legacy() is False


def test_propagation_switch_reads_amund(monkeypatch):
    monkeypatch.setenv("AMUND_PROPAGATE_TRACE_CONTEXT", "false")
    assert propagation.propagation_enabled() is False
    monkeypatch.setenv("AMUND_PROPAGATE_TRACE_CONTEXT", "true")
    assert propagation.propagation_enabled() is True


def test_capture_switches_read_amund(monkeypatch):
    monkeypatch.setenv("AMUND_CAPTURE_INFRA", "0")
    assert infra_capture.capture_enabled("AMUND_CAPTURE_DB") is False
    monkeypatch.setenv("AMUND_CAPTURE_DB", "1")
    assert infra_capture.capture_enabled("AMUND_CAPTURE_DB") is True


def test_queue_consumer_switch_reads_amund(monkeypatch):
    monkeypatch.setenv("AMUND_CAPTURE_QUEUE_CONSUMER", "1")
    assert queue_capture._consumer_enabled() is True
    monkeypatch.setenv("AMUND_CAPTURE_QUEUE_CONSUMER", "0")
    assert queue_capture._consumer_enabled() is False
