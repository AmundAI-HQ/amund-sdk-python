"""Tool-call arguments in an Anthropic reply are sent as JSON (amund-agile#589 F8)."""

from __future__ import annotations

import json
from types import SimpleNamespace

from amund.adapters.anthropic import _extract_output_text


def test_tool_arguments_are_json_not_a_python_repr():
    args = {"title": "Can't fit", "ok": True, "note": None}
    reply = SimpleNamespace(
        content=[
            SimpleNamespace(type="text", text="Here you go."),
            SimpleNamespace(type="tool_use", name="compare", input=args),
            SimpleNamespace(type="tool_use", name="refresh", input={}),
        ]
    )
    first, second, third = _extract_output_text(reply).split("\n")
    assert first == "Here you go."
    label, _, raw = second.partition(" ")
    assert label == "[tool_use:compare]"
    assert json.loads(raw) == args
    assert third == "[tool_use:refresh]"
