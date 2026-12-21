"""Tests for release= alias of agent_version (REL-ID-02)."""

from __future__ import annotations

import pytest

import amund
from amund._internal.attribution import (
    MAX_AGENT_VERSION_LEN,
    clean_agent_version,
    resolve_agent_version_alias,
)


@pytest.mark.req("REL-ID-02")
def test_clean_agent_version_strips_control_chars_and_truncates() -> None:
    assert clean_agent_version("v1\x00\x07\n.2\x7f") == "v1.2"
    long_val = "a" * (MAX_AGENT_VERSION_LEN + 20)
    assert len(clean_agent_version(long_val) or "") == MAX_AGENT_VERSION_LEN
    assert clean_agent_version("\x00\x1f   ") is None


@pytest.mark.req("REL-ID-02")
def test_resolve_alias_accepts_matching_or_single() -> None:
    assert resolve_agent_version_alias(None, "v2") == "v2"
    assert resolve_agent_version_alias("v2", None) == "v2"
    assert resolve_agent_version_alias(" v2 ", "v2\n") == "v2"
    assert resolve_agent_version_alias(None, None) is None


@pytest.mark.req("REL-ID-02")
def test_init_raises_on_conflicting_release_and_agent_version() -> None:
    fake_key = "mhq_test_key"  # pragma: allowlist secret
    with pytest.raises(ValueError, match="conflicting"):
        amund.init(api_key=fake_key, release="v2", agent_version="v3")
    with pytest.raises(ValueError, match="conflicting"):
        amund.init(api_key=fake_key, release="", agent_version="v1")


@pytest.mark.req("REL-ID-02")
def test_run_raises_on_conflicting_release_and_agent_version() -> None:
    with pytest.raises(ValueError, match="conflicting"):
        amund.run("support-bot", release="v2", agent_version="v3")


@pytest.mark.req("REL-ID-02")
def test_run_sets_agent_version_from_release_alias() -> None:
    tr = amund.run("support-bot", release="v2.1\x00")
    with tr:
        assert tr._state is not None
        assert tr._state.agent_version == "v2.1"
