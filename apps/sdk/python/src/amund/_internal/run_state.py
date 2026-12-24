"""``amund.run.*`` wire attributes: run state and the root marker (experimental).

EVAL-SETTLE-03, -09 and -15. The server reads a run's state and its root span
from these attributes to decide when the run can be scored.

Internally they travel under one key of the span dict (``RUN_ATTRIBUTES_KEY``),
apart from the span's ``metadata``: on OTLP they must be plain span attributes,
not ``amund.metadata.*``. On the JSON path the server reads them from metadata,
so ``fold_run_attributes`` puts them there.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("amund")

RUN_ROOT_ATTR = "amund.run.root"
RUN_STATE_ATTR = "amund.run.state"
RUN_STATE_REASON_ATTR = "amund.run.state_reason"

STATE_OPEN = "open"
STATE_WAITING = "waiting"
STATE_ENDED_OPEN = "ended_open"
STATE_DONE = "done"

STATE_REASONS = frozenset({"human", "external", "scheduled"})

RUN_ATTRIBUTES_KEY = "run_attributes"

_reason_warned = False


def clean_state_reason(reason: Any) -> str | None:
    """The normalised reason, or None (with a one-time warning) when invalid.

    The warning never includes the value: it may be customer text.
    """
    global _reason_warned
    if isinstance(reason, str):
        cleaned = reason.strip().lower()
        if cleaned in STATE_REASONS:
            return cleaned
    if _reason_warned:
        logger.debug("amund: run state reason dropped")
        return None
    _reason_warned = True
    logger.warning(
        "amund: a mark_waiting() reason that is not 'human', 'external' or "
        "'scheduled' was dropped; the run is still marked as waiting. This "
        "warning prints once per process."
    )
    return None


def run_attributes(
    *, root: bool = False, state: str | None = None, reason: str | None = None
) -> dict[str, Any]:
    """Build the attribute dict; absent facts are left out."""
    attrs: dict[str, Any] = {}
    if root:
        attrs[RUN_ROOT_ATTR] = True
    if state is not None:
        attrs[RUN_STATE_ATTR] = state
        if state == STATE_WAITING and reason is not None:
            attrs[RUN_STATE_REASON_ATTR] = reason
    return attrs


def fold_run_attributes(entry: dict[str, Any]) -> dict[str, Any]:
    """``entry`` for the JSON path: run attributes moved into span metadata."""
    spans = []
    for span in entry["spans"]:
        attrs = span.get(RUN_ATTRIBUTES_KEY)
        if attrs:
            span = {k: v for k, v in span.items() if k != RUN_ATTRIBUTES_KEY}
            span["metadata"] = {**(span.get("metadata") or {}), **attrs}
        spans.append(span)
    return {**entry, "spans": spans}
