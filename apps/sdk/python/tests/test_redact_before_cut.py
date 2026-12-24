"""A secret that straddles a size limit must not survive the cut."""

from __future__ import annotations

import json

import pytest

from amund import tracing
from amund._internal.redaction import RedactionConfig, redact_for_cut
from amund.adapters import _retrieval, anthropic, google_genai, langgraph, openai
from amund.adapters.langchain import AmundCallbackHandler
from amund.adapters.openai_agents import _safe_json
from amund.context import decomposer
from amund.otel_provider import _redact_attr_value, cap_bytes

FAKE_VALUE = "ghp_" + "a1B2" * 9  # fabricated


@pytest.fixture(autouse=True)
def _redaction_on():
    before = tracing._redaction_config
    tracing._set_redaction_config(RedactionConfig.build())
    yield
    tracing._set_redaction_config(before)


CUTTERS = {
    "openai_agents": (lambda s: _safe_json(s), 4096),
    "openai_agents_list": (lambda s: _safe_json([s]), 4094),
    "openai": (openai._truncate, 4096),
    "anthropic": (anthropic._truncate, 4096),
    "google": (google_genai._truncate, 4096),
    "context": (decomposer._truncate, 4096),
    "retrieval": (_retrieval._truncate, _retrieval.MAX_CONTENT_BYTES),
    "langgraph": (
        langgraph._truncate_for_segment,
        langgraph._SEGMENT_CONTENT_MAX_BYTES,
    ),
    "otel_field": (lambda s: cap_bytes(s, 1000), 1000),
}


@pytest.mark.parametrize("name", CUTTERS)
@pytest.mark.parametrize("kept", [6, 20, 39])
def test_split_secret_is_not_left_behind(name, kept):
    cut, limit = CUTTERS[name]
    text = "x" * (limit - kept - 1) + " " + FAKE_VALUE + " tail" * 50
    out = json.dumps(cut(text))
    assert FAKE_VALUE[:6] not in out
    assert "xxxx" in out


def test_langchain_preview_does_not_keep_half_a_secret():
    keep = 65536 // 2
    value = {"a": "x" * (keep - 30) + " " + FAKE_VALUE + " y" * 30000}
    out = AmundCallbackHandler()._ensure_dict(value)
    assert out["_truncated"] is True
    assert FAKE_VALUE[:6] not in out["preview"]


def test_redaction_that_shortens_text_does_not_pull_in_a_split_secret():
    # Early matches shrink the text, moving the end of the window into the result.
    text = ("someone.with.a.long.name@example.com " * 400)[:5000]
    text = text + "x" * (4096 + 4096 - len(text) - 20) + " " + FAKE_VALUE + "z" * 5000
    assert FAKE_VALUE[:6] not in redact_for_cut(text, 4096)


def test_disabled_redaction_leaves_text_alone():
    tracing._set_redaction_config(RedactionConfig.build(enabled=False))
    text = "x" * 4080 + " " + FAKE_VALUE
    assert redact_for_cut(text, 4096) == text


def test_everything_under_a_secret_key_is_redacted_in_a_json_attribute():
    raw = json.dumps({"credentials": {"user": "u1", "value": "v1"}, "n": 1})
    out = json.loads(_redact_attr_value(raw, RedactionConfig.build()))
    assert out == {
        "credentials": {"user": "[REDACTED:secret]", "value": "[REDACTED:secret]"},
        "n": 1,
    }


@pytest.mark.parametrize("closed", [True, False])
def test_pem_block_is_redacted(closed):
    label = "PRIVATE" + " KEY-----"
    text = f"a -----BEGIN {label}\nProc-Type: 4\nMIIEabc+/=\n"
    text += f"-----END {label} b" if closed else ""
    out = RedactionConfig.build().redact_string(text)
    assert out == ("a [REDACTED:api_key] b" if closed else "a [REDACTED:api_key]")


# Fabricated, and joined at run time so no key-shaped literal is stored.
_BODY = "aB3dE" * 8
_KEY = "[REDACTED:api_key]"
NEW_FORMATS = {
    "google": ("AIza" + _BODY[:35], _KEY),
    "gitlab": ("glpat-" + _BODY[:20], _KEY),
    "npm": ("npm_" + _BODY[:36], _KEY),
    "hugging_face": ("hf_" + _BODY[:34], _KEY),
    "slack_webhook": ("https://hooks.slack.com/" + "services/T0/B0/" + _BODY, _KEY),
    "aws_signed_url": ("a?X-Amz-Signature=" + _BODY + "&x=1", f"a?{_KEY}&x=1"),
    "azure_signed_url": ("a?sv=1&sig=" + _BODY + "%3D", f"a?sv=1{_KEY}"),
    "bearer": ("got Bearer " + _BODY + " back", f"got {_KEY} back"),
    "url_login": ("postgres://app:" + _BODY + "@db/orders", f"{_KEY}db/orders"),
}


@pytest.mark.parametrize("name", NEW_FORMATS)
def test_key_format_is_redacted(name):
    text, expected = NEW_FORMATS[name]
    assert RedactionConfig.build().redact_string(text) == expected
