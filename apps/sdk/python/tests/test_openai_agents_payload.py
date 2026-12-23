"""Message objects inside a list payload keep their structure (amund-agile#325)."""

from __future__ import annotations

import pytest

from amund.adapters.openai_agents import _safe_json


def test_message_objects_are_structured_not_repr():
    messages = pytest.importorskip("langchain_core.messages")
    out = _safe_json([messages.HumanMessage(content="hi")])
    assert out["value"][0]["type"] == "human"
    assert out["value"][0]["content"] == "hi"


@pytest.mark.parametrize(
    "value",
    [
        [{"row": i, "text": "x" * 40} for i in range(200)],
        {"rows": ["x" * 40] * 200},
        "x" * 5000,
    ],
    ids=["list", "dict", "str"],
)
def test_shortened_payload_is_always_flagged(value):
    out = _safe_json(value)
    assert out["_truncated"] is True
    assert out["text"].endswith("...[truncated]")


@pytest.mark.parametrize("value", [[1, 2], {"a": 1}, "short", {}])
def test_complete_payload_is_never_flagged(value):
    assert "_truncated" not in _safe_json(value)
