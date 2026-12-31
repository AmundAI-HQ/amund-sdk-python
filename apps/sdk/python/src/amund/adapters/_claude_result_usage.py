"""Bring the ``llm`` spans of a claude-agent-sdk run in line with its ResultMessage.

The usage on an ``AssistantMessage`` is what was known when one of its content blocks
finished: input and cache tokens are right, ``output_tokens`` is a partial count (often
1). The true totals are only on the ``ResultMessage``:

- ``model_usage``: per model, every call of the query (main loop, sub-agents,
  compaction). Cumulative over a connection, so each result is read as the difference
  from the one before. ``/clear`` restarts the running total.
- ``usage``: the main loop's calls of this turn only.
- ``total_cost_usd``: Claude's own estimate, cumulative like ``model_usage``.

After a result, the spans recorded since the previous one add up to exactly its tokens
and cost. Tokens that no recorded call can explain (a call that was never streamed)
become one extra span per model, marked ``usage_source: "result_message"``. Claude does
not report output per call, so missing output goes on the last call it can belong to.

Mirrors ``anthropic-agent-sdk/result-usage.ts`` in the TypeScript SDK: keep them in
step.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from amund.pricing import calculate_cost

if TYPE_CHECKING:
    from collections.abc import Callable

    from amund.spans import SpanData

# ``input`` excludes cache tokens, as in the Messages API.
_FIELDS = ("input", "cache_read", "cache_write", "output")
_USAGE_KEYS = (
    "input_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "output_tokens",
)
_MODEL_USAGE_KEYS = (
    "inputTokens",
    "cacheReadInputTokens",
    "cacheCreationInputTokens",
    "outputTokens",
)

Counts = dict[str, int]


@dataclass
class _Group:
    """One model's share of a result, and the spans that belong to it."""

    model: str
    canonical_model: str | None
    target: Counts
    cost: float
    spans: list[SpanData] = field(default_factory=list)


def _num(value: Any) -> float:
    if isinstance(value, (int, float)) and math.isfinite(value) and value > 0:
        return float(value)
    return 0.0


def _read_counts(raw: Any, keys: tuple[str, ...]) -> Counts | None:
    """None when absent (older SDKs) or zeroed (crash and startup-error results)."""
    if not isinstance(raw, dict):
        return None
    counts = {f: int(_num(raw.get(k))) for f, k in zip(_FIELDS, keys, strict=True)}
    return counts if any(counts.values()) else None


def read_usage(raw: Any) -> Counts | None:
    """Token counts of a Messages API ``usage`` block."""
    return _read_counts(raw, _USAGE_KEYS)


def _base_model(model: str) -> str:
    """``claude-opus-4-6[1m]`` is billed under its own key, served without the tag."""
    return re.sub(r"\[[^\]]*\]$", "", model)


def _same_model(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    first, second = (re.sub(r"-\d{8}$", "", _base_model(m)) for m in (a, b))
    return first == second


def _counts_of(span: SpanData) -> Counts:
    read = span.cached_input_tokens or 0
    write = span.cache_write_tokens or 0
    return {
        "input": max(0, (span.input_tokens or 0) - read - write),
        "cache_read": read,
        "cache_write": write,
        "output": span.output_tokens or 0,
    }


def set_counts(span: SpanData, counts: Counts) -> None:
    """Write token counts to a span and price them from the pricing table."""
    read, write = counts["cache_read"], counts["cache_write"]
    total_input = counts["input"] + read + write
    span.input_tokens = total_input or None
    span.output_tokens = counts["output"] or None
    span.total_tokens = (total_input + counts["output"]) or None
    # MHQ-1236: 0 when usage was reported without cache activity.
    span.cached_input_tokens = read
    span.cache_write_tokens = write
    # ``calculate_cost`` takes the cache reads out of ``input_tokens`` itself. Cache
    # writes are priced on their own, so they must not be in it.
    cost = (
        calculate_cost(
            input_tokens=counts["input"] + read,
            output_tokens=counts["output"],
            model=span.model,
            cached_input_tokens=read,
            cache_write_tokens=write,
        )
        if span.model
        else None
    )
    span.cost_usd = round(cost, 6) if cost is not None else None


def _sum(spans: list[SpanData], name: str) -> int:
    return sum(_counts_of(s)[name] for s in spans)


def _add(span: SpanData, name: str, tokens: int) -> None:
    counts = _counts_of(span)
    set_counts(span, {**counts, name: counts[name] + tokens})


def _settle_cost(spans: list[SpanData], cost: float) -> None:
    """Share ``cost`` by estimated cost, or by tokens when no span is priced."""
    weights: list[float] = [s.cost_usd or 0.0 for s in spans]
    if not any(weights):
        weights = [float(s.total_tokens or 0) for s in spans]
    total = sum(weights)
    if total <= 0:
        return
    for span, weight in zip(spans, weights, strict=True):
        span.cost_usd = round(weight * cost / total, 10)


class ResultUsage:
    """Usage of one CLI connection. ``record`` each call, ``apply`` each result."""

    def __init__(self) -> None:
        # Calls no result has covered yet: (span, made by a sub-agent).
        self._calls: list[tuple[SpanData, bool]] = []
        self._previous: dict[str, tuple[Counts, float]] = {}
        self._previous_cost = 0.0

    def record(self, span: SpanData, is_subagent: bool) -> None:
        self._calls.append((span, is_subagent))

    def apply(self, msg: Any, new_span: Callable[[str], SpanData]) -> bool:
        """Settle the recorded calls. False when the result says nothing about usage.

        ``new_span(model)`` adds an ``llm`` span to the trace for a call that was never
        streamed.
        """
        usage = read_usage(getattr(msg, "usage", None))
        raw_models = getattr(msg, "model_usage", None)
        models = {
            model: (counts, _num(raw.get("costUSD")), raw.get("canonicalModel"))
            for model, raw in (
                raw_models.items() if isinstance(raw_models, dict) else ()
            )
            if (counts := _read_counts(raw, _MODEL_USAGE_KEYS)) is not None
        }
        running_cost = _num(getattr(msg, "total_cost_usd", None))
        if usage is None and not models and not running_cost:
            return False

        cost: float | None = None
        if running_cost:
            # A lower running total means it restarted.
            restarted = running_cost < self._previous_cost
            cost = running_cost - (0.0 if restarted else self._previous_cost)
            self._previous_cost = running_cost

        if models:
            self._apply_models(models, usage, cost, new_span)
        else:
            self._apply_main_loop(usage, cost, new_span)
        self._calls = []
        return True

    def _main_spans(self) -> list[SpanData]:
        return [span for span, is_subagent in self._calls if not is_subagent]

    def _apply_models(
        self,
        models: dict[str, tuple[Counts, float, str | None]],
        usage: Counts | None,
        cost: float | None,
        new_span: Callable[[str], SpanData],
    ) -> None:
        restarted = any(
            model not in models or any(models[model][0][f] < before[f] for f in _FIELDS)
            for model, (before, _) in self._previous.items()
        )
        previous = {} if restarted else self._previous
        self._previous = {m: (counts, c) for m, (counts, c, _) in models.items()}

        nothing: tuple[Counts, float] = (dict.fromkeys(_FIELDS, 0), 0.0)
        groups = []
        for model, (counts, model_cost, canonical) in models.items():
            before, before_cost = previous.get(model, nothing)
            groups.append(
                _Group(
                    model,
                    canonical,
                    {f: counts[f] - before[f] for f in _FIELDS},
                    max(0.0, model_cost - before_cost),
                )
            )

        # A call under a name the result does not use still belongs to one of them.
        strays: list[SpanData] = []
        for span, _ in self._calls:
            group = next((g for g in groups if g.model == span.model), None) or next(
                (
                    g
                    for g in groups
                    if _same_model(g.model, span.model)
                    or _same_model(g.canonical_model, span.model)
                ),
                None,
            )
            (group.spans if group else strays).append(span)
        if strays:
            next((g for g in groups if not g.spans), groups[0]).spans.extend(strays)

        # ``usage`` says how much of the missing output is the main loop's.
        main = self._main_spans()
        if usage and main:
            group = next(g for g in groups if any(s is main[-1] for s in g.spans))
            missing = min(
                usage["output"] - _sum(main, "output"),
                group.target["output"] - _sum(group.spans, "output"),
            )
            if missing > 0:
                _add(main[-1], "output", missing)

        for group in groups:
            self._settle_tokens(group.spans, group.target, group.model, new_span)
        if any(model_cost for _, model_cost, _ in models.values()):
            for group in groups:
                _settle_cost(group.spans, group.cost)
        elif cost is not None:
            _settle_cost([s for g in groups for s in g.spans], cost)

    def _apply_main_loop(
        self,
        usage: Counts | None,
        cost: float | None,
        new_span: Callable[[str], SpanData],
    ) -> None:
        """SDKs without ``model_usage``: main-loop tokens, and cost for everything."""
        main = self._main_spans()
        if usage:
            model = main[-1].model if main else None
            self._settle_tokens(main, usage, model, new_span)
        if cost is not None:
            _settle_cost(main + [s for s, is_sub in self._calls if is_sub], cost)

    @staticmethod
    def _settle_tokens(
        spans: list[SpanData],
        target: Counts,
        model: str | None,
        new_span: Callable[[str], SpanData],
    ) -> None:
        """Make ``spans`` add up to ``target``."""
        missing = dict.fromkeys(_FIELDS, 0)
        for name in _FIELDS:
            diff = target[name] - _sum(spans, name)
            missing[name] = max(0, diff)
            for span in reversed(spans):
                if diff >= 0:
                    break
                cut = min(_counts_of(span)[name], -diff)
                if cut:
                    _add(span, name, -cut)
                diff += cut
        if not any(missing.values()):
            return
        # Streamed input counts are exact, so missing input means a call we never saw.
        if spans and not any(missing[f] for f in _FIELDS if f != "output"):
            _add(spans[-1], "output", missing["output"])
        elif model:
            extra = new_span(_base_model(model))
            set_counts(extra, missing)
            spans.append(extra)
