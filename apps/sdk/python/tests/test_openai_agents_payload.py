"""Message objects inside a list payload keep their structure (amund-agile#325)."""

from __future__ import annotations

import pytest

from amund.adapters.openai_agents import _safe_json


def test_message_objects_are_structured_not_repr():
    messages = pytest.importorskip("langchain_core.messages")
    out = _safe_json([messages.HumanMessage(content="hi")])
    assert out["value"][0]["type"] == "human"
    assert out["value"][0]["content"] == "hi"
