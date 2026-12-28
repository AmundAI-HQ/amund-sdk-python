"""Redaction must not leave broken JSON when a match touches an escape."""

from __future__ import annotations

import json

import pytest

from amund._internal.redaction import RedactionConfig
from amund.otel_provider import _redact_attr

KEYS = ["amund.user_metadata", "gen_ai.input.messages"]


@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Hi\na@b.com", "Hi\n[REDACTED:email]"),
        ("Hi\ta@b.com\nbye", "Hi\t[REDACTED:email]\nbye"),
        ("C:\\a@b.com", "C:\\[REDACTED:email]"),
        ("josé@b.com", "jos[REDACTED:email]"),
        ("joséa@b.com", "jos[REDACTED:email]"),
        (
            'say "password=hunter2hunter2"',  # pragma: allowlist secret
            'say "[REDACTED:secret]"',
        ),
    ],
)
def test_a_match_that_touches_an_escape_leaves_readable_json(key, text, expected):
    sent = _redact_attr(
        key, json.dumps({"note": text, text: 1}), RedactionConfig.build()
    )
    assert json.loads(sent) == {"note": expected, expected: 1}


def test_the_rest_of_the_payload_is_unchanged():
    sent = _redact_attr(
        KEYS[1],
        '{"id": 12345678901234567890, "x": 1.10, "n": "a\\nb", "t": "\\na@b.com"}',
        RedactionConfig.build(),
    )
    assert sent == (
        '{"id": 12345678901234567890, "x": 1.10, "n": "a\\nb", '
        '"t": "\\n[REDACTED:email]"}'
    )


def test_a_custom_pattern_that_spans_json_syntax_still_applies():
    config = RedactionConfig.build(extra_patterns=[r'"mrn": "\d+'])
    sent = _redact_attr(KEYS[1], '{"mrn": "77", "t": "\\na@b.com"}', config)
    assert "77" not in sent
    assert "a@b.com" not in sent
