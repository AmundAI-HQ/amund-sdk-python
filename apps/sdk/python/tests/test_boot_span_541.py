"""Tests ensuring SDK boot spans are never emitted as type=agent (amund-agile#541)."""

from __future__ import annotations

import sys

from amund._internal.agent_name import entry_script_stem, is_boot_span_name
from amund.spans import SpanType
from amund.tracing import run


def test_boot_script_stems_are_ignored_by_entry_script_stem(monkeypatch):
    for script in ("/app/morse_boot.py", "/app/amund_boot.py", "sdk_boot.py"):
        monkeypatch.setattr(sys, "argv", [script])
        monkeypatch.setattr(sys.modules["__main__"], "__spec__", None, raising=False)
        assert entry_script_stem() is None


def test_boot_span_emits_custom_type_not_agent():
    assert is_boot_span_name("morse_boot") is True
    assert is_boot_span_name("amund_boot") is True
    assert is_boot_span_name("shopping-agent") is False

    with run("morse_boot") as ctx:
        assert ctx._root_span is not None
        assert ctx._root_span.type == SpanType.CUSTOM

    with run("shopping-agent") as ctx:
        assert ctx._root_span is not None
        assert ctx._root_span.type == SpanType.AGENT
