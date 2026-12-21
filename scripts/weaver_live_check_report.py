#!/usr/bin/env python3
"""Summarize OTel Weaver live-check JSON output for CI step summaries.

Spec ref: claims-ledger-implementation-spec-v1 §8, §9 (amund-agile#624).

IMPORTANT:
- GenAI agent semantic conventions are still Development status (pinned version).
- Conformance is reported as conformance only — NEVER as success or correctness.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

TOOL_CALL_ID_KEYS = {
    "gen_ai.tool.call.id",
    "tool_call_id",
    "amund.metadata.tool_call_id",
}
ERROR_KEYS = {
    "error.type",
    "error",
    "amund.error",
    "exception.type",
    "amund.metadata.error",
}
RETRY_KEYS = {
    "amund.retry.count",
    "retry_count",
    "http.request.resend_count",
    "amund.metadata.retry_count",
}


def _collect_advice_ids(attr: dict[str, Any]) -> list[str]:
    result = attr.get("live_check_result") or {}
    return [str(a.get("id", "unknown")) for a in result.get("all_advice") or []]


def _present_keys(attrs: list[dict[str, Any]], candidates: set[str]) -> list[str]:
    return sorted({a.get("name", "") for a in attrs if a.get("name") in candidates})


def build_report(
    data: dict[str, Any],
    *,
    weaver_version: str,
    semconv_version: str,
    label: str,
) -> str:
    stats = data.get("statistics") or {}
    samples = data.get("samples") or []
    level_counts = stats.get("advice_level_counts") or {}
    type_counts = stats.get("advice_type_counts") or {}
    seen_reg = sorted(
        k for k, v in (stats.get("seen_registry_attributes") or {}).items() if v
    )
    seen_non_reg = sorted(
        k for k, v in (stats.get("seen_non_registry_attributes") or {}).items() if v
    )

    lines: list[str] = [
        f"## OTel Weaver Live-Check Report ({label})",
        "",
        "> **Conformance only — never implies success.**",
        "> This report measures telemetry schema conformance against pinned OpenTelemetry",
        "> semantic conventions. Schema conformance does not verify business outcomes,",
        "> task completion, or agent correctness (spec §9).",
        ">",
        f"> **Pinned versions:** Weaver `{weaver_version}` · "
        f"OpenTelemetry semantic-conventions `{semconv_version}` "
        "(GenAI agent spans are still **Development** status).",
        ">",
        "> **Mode:** Non-blocking (`continue-on-error: true`).",
        "",
        "### Summary Counts",
        "",
        "| Metric | Count |",
        "| :--- | ---: |",
        f"| Samples inspected | {len(samples)} |",
        f"| Registry attributes seen | {len(seen_reg)} |",
        f"| Non-registry attributes seen | {len(seen_non_reg)} |",
        f"| Advice: violation | {level_counts.get('violation', 0)} |",
        f"| Advice: improvement (incl. `not_stable`) | {level_counts.get('improvement', 0)} |",
        f"| Advice: information | {level_counts.get('information', 0)} |",
        "",
    ]

    if type_counts:
        lines.extend(
            [
                "### Advice Types",
                "",
                "| Advice ID | Count |",
                "| :--- | ---: |",
            ]
        )
        for advice_id, count in sorted(type_counts.items()):
            lines.append(f"| `{advice_id}` | {count} |")
        lines.append("")

    lines.extend(
        [
            "### Observed Attributes per Span",
            "",
            "| Span | Tool-Call IDs | Errors | Retries | Non-registry / Flagged | Missing Expected |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
    )

    for sample in samples:
        span = sample.get("span") or {}
        name = span.get("name") or "<unnamed>"
        attrs = span.get("attributes") or []

        tool_ids = _present_keys(attrs, TOOL_CALL_ID_KEYS)
        errors = _present_keys(attrs, ERROR_KEYS)
        retries = _present_keys(attrs, RETRY_KEYS)

        flagged: list[str] = []
        for attr in attrs:
            advice_ids = _collect_advice_ids(attr)
            interesting = [a for a in advice_ids if a != "not_stable"]
            if interesting:
                flagged.append(f"`{attr.get('name')}` ({', '.join(interesting)})")

        missing_expected: list[str] = []
        op_name = next(
            (a.get("value") for a in attrs if a.get("name") == "gen_ai.operation.name"),
            None,
        )
        if op_name == "execute_tool" and not tool_ids:
            missing_expected.append("`gen_ai.tool.call.id`")
        if not op_name:
            missing_expected.append("`gen_ai.operation.name`")

        def _fmt(items: list[str]) -> str:
            return ", ".join(items) if items else "—"

        lines.append(
            f"| `{name}` | {_fmt([f'`{k}`' for k in tool_ids])} "
            f"| {_fmt([f'`{k}`' for k in errors])} "
            f"| {_fmt([f'`{k}`' for k in retries])} "
            f"| {_fmt(flagged)} "
            f"| {_fmt(missing_expected)} |"
        )

    lines.append("")
    if seen_non_reg:
        lines.extend(
            [
                "### Non-Registry Attributes Arrived",
                "",
                ", ".join(f"`{k}`" for k in seen_non_reg),
                "",
            ]
        )

    lines.extend(
        [
            "---",
            "Note: `not_stable` advisories are expected for GenAI agent attributes because",
            "those conventions remain in **Development** status.",
        ]
    )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input_json", type=Path, help="Path to Weaver live_check.json")
    parser.add_argument("--weaver-version", required=True)
    parser.add_argument("--semconv-version", required=True)
    parser.add_argument("--label", default="SDK fixtures")
    parser.add_argument(
        "--out", type=Path, default=None, help="Optional Markdown output path"
    )
    args = parser.parse_args(argv)

    data = json.loads(args.input_json.read_text(encoding="utf-8"))
    report = build_report(
        data,
        weaver_version=args.weaver_version,
        semconv_version=args.semconv_version,
        label=args.label,
    )
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report, encoding="utf-8")
    sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
