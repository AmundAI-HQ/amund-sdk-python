"""AMUND_SDK_DISABLE_TELEMETRY=1 also stops the list of imported libraries."""

from __future__ import annotations

import sys
import threading

import httpx
import pytest

import amund
from amund.instrumentation import imports


@pytest.fixture
def posts(monkeypatch):
    """URLs and bodies of every ``httpx.post`` the dependency scan makes."""
    amund._reset_for_testing()
    seen: list[tuple[str, dict]] = []
    monkeypatch.setattr(httpx, "post", lambda url, **kw: seen.append((url, kw["json"])))
    monkeypatch.setattr(imports, "scan_imported_libraries", lambda: {"openai": "1.0"})
    yield seen
    imports.uninstall_import_watcher()
    amund._reset_for_testing()


def _join_threads(before: set[threading.Thread]) -> None:
    for t in set(threading.enumerate()) - before:
        if "_post" in t.name:
            t.join(timeout=5)


def _late_import() -> None:
    """Drive the installed watcher as a first import of a tracked library would."""
    for finder in list(sys.meta_path):
        if isinstance(finder, imports.AVImportWatcher):
            finder.find_spec("chromadb", None)


def test_sent_by_default_at_init_and_on_late_import(posts):
    before = set(threading.enumerate())
    amund.init(api_key="mhq_test_key")  # pragma: allowlist secret
    _late_import()
    _join_threads(before)
    # init() itself may import other tracked libraries, so this is a subset check.
    assert {"openai", "chromadb"} <= {
        lib for _, body in posts for lib in body["libraries"]
    }
    # The test endpoint, which also proves conftest keeps tests off production.
    assert {url for url, _ in posts} == {
        "http://localhost:0/api/v1/ingest/dependencies"
    }


def test_opt_out_sends_nothing_and_keeps_the_sdk_on(monkeypatch, posts):
    monkeypatch.setenv("AMUND_SDK_DISABLE_TELEMETRY", "1")
    before = set(threading.enumerate())
    amund.init(api_key="mhq_test_key")  # pragma: allowlist secret
    _late_import()
    _join_threads(before)
    assert posts == []
    assert amund._client is not None


def test_opt_out_set_after_init_stops_late_imports(monkeypatch, posts):
    before = set(threading.enumerate())
    amund.init(api_key="mhq_test_key")  # pragma: allowlist secret
    _join_threads(before)
    posts.clear()
    monkeypatch.setenv("AMUND_SDK_DISABLE_TELEMETRY", "1")
    _late_import()
    _join_threads(before)
    assert posts == []
