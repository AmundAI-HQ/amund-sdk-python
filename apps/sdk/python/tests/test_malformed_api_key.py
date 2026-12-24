"""A badly pasted API key must not break the host app: one log line, SDK off."""

from __future__ import annotations

import logging

import pytest

import amund


@pytest.fixture(autouse=True)
def _reset():
    amund._reset_for_testing()
    yield
    amund._reset_for_testing()


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The SDK's own warnings; leftover exporters in other tests log their own."""
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and r.name.startswith("amund")
    ]


@pytest.mark.parametrize(
    "bad_key",
    [
        "mhq_test key",
        "mhq_test\nkey",
        "mhq_test\r\nkey",
        "mhq_\x00key",
        "mhq_\x7fkey",
        "mhq_ab\u2022\u2022\u2022\u2022",  # copied while masked
        "mhq_ab\u200bcd",  # zero-width space
    ],
)
def test_init_with_a_malformed_key_warns_once_and_stays_off(caplog, bad_key):
    with caplog.at_level(logging.DEBUG, logger="amund"):
        amund.init(api_key=bad_key)  # must not raise
        amund.init(api_key=bad_key)
    assert amund._client is None
    (warning,) = _warnings(caplog)
    assert "space or line break" in warning
    assert "tracing is off" in warning
    # amund-agile#446: the key itself never reaches a log.
    assert "mhq_" not in caplog.text


def test_malformed_env_key_keeps_auto_init_off_and_user_code_running(
    monkeypatch, caplog
):
    monkeypatch.setenv("AMUND_API_KEY", "mhq_test key")  # pragma: allowlist secret
    with caplog.at_level(logging.WARNING, logger="amund"):
        with amund.run("agent"), amund.span("step"):
            result = 1 + 1
        amund.track(agent_id="agent", run_data={})
        assert amund.record_outcome_by_key(key_type="t", key_value="1") is None
    assert result == 2
    assert amund._client is None
    (warning,) = _warnings(caplog)
    assert "looks malformed" in warning


def test_get_prompt_still_raises_its_own_error(monkeypatch):
    monkeypatch.setenv("AMUND_API_KEY", "mhq_test key")  # pragma: allowlist secret
    with pytest.raises(amund.PromptError):
        amund.get_prompt("p")


def test_space_around_the_key_is_ignored_like_in_the_env_var(caplog):
    with caplog.at_level(logging.WARNING, logger="amund"):
        amund.init(api_key=" mhq_test_key\n")  # pragma: allowlist secret
    assert amund._client is not None
    assert amund._client._api_key == "mhq_test_key"  # pragma: allowlist secret
    assert _warnings(caplog) == []
