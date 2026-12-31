"""Public SDK surface contract test (Track A — A1b).

Extracts the live signatures of the public outcome & tracing entrypoints from
the imported ``amund`` package using ``inspect.signature`` and asserts exact
equality with the committed ``sdk_surface.json``.

API and web install-snippet tests validate their generated Python snippets
against a copy of ``sdk_surface.json`` pinned to this SDK version. Any
signature drift here fails in the SDK's own CI before it can silently break
snippets downstream.
"""

from __future__ import annotations

import inspect
import json
import tomllib
from pathlib import Path
from typing import Any

import amund
from amund.tracing import TracedRun

SDK_ROOT = Path(__file__).resolve().parents[1]
SURFACE_PATH = SDK_ROOT / "sdk_surface.json"
PYPROJECT_PATH = SDK_ROOT / "pyproject.toml"


def _extract_callable_surface(fn: Any, *, drop_self: bool = False) -> dict[str, Any]:
    sig = inspect.signature(fn)
    params: list[dict[str, Any]] = []
    for idx, param in enumerate(sig.parameters.values()):
        if drop_self and idx == 0 and param.name == "self":
            continue
        is_required = param.default is inspect.Parameter.empty and param.kind not in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        )
        params.append(
            {
                "name": param.name,
                "kind": param.kind.name.lower(),
                "required": is_required,
            }
        )
    return {"parameters": params}


def build_live_surface() -> dict[str, Any]:
    """Build the current public surface snapshot from the live ``amund`` package."""
    pyproject = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
    project_version = pyproject["project"]["version"]
    assert amund.__version__ == project_version, (
        f"amund.__version__ ({amund.__version__!r}) != "
        f"pyproject.toml version ({project_version!r})"
    )

    return {
        "sdk": "amund",
        "version": project_version,
        "symbols": {
            "run": _extract_callable_surface(amund.run),
            "link_record": _extract_callable_surface(amund.link_record),
            "set_outcome": _extract_callable_surface(amund.set_outcome),
            "TracedRun.set_outcome": _extract_callable_surface(
                TracedRun.set_outcome, drop_self=True
            ),
            "record_outcome_by_key": _extract_callable_surface(
                amund.record_outcome_by_key
            ),
        },
    }


def test_sdk_surface_matches_committed_contract() -> None:
    """Committed ``sdk_surface.json`` must match live ``amund`` signatures exactly."""
    assert SURFACE_PATH.is_file(), (
        f"Missing {SURFACE_PATH}. Commit the generated sdk_surface.json."
    )
    committed = json.loads(SURFACE_PATH.read_text(encoding="utf-8"))
    live = build_live_surface()
    assert committed == live, (
        "sdk_surface.json is out of sync with live amund signatures. "
        "Update apps/sdk/python/sdk_surface.json (and sync downstream snippet "
        "contract tests) if this public API change is intentional."
    )
