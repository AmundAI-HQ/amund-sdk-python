"""Unit tests for scripts/weaver_live_check_report.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import weaver_live_check_report as report  # noqa: E402


def test_build_report_valid_json_and_registry_attrs() -> None:
    data = {
        "statistics": {
            "advice_level_counts": {"violation": 1, "improvement": 2},
            "advice_type_counts": {"not_stable": 2, "deprecated": 1},
            "seen_registry_attributes": {"gen_ai.operation.name": 2, "unused": 0},
            "seen_non_registry_attributes": {"amund.custom": 1},
        },
        "samples": [
            {
                "span": {
                    "name": "execute_tool fetch",
                    "attributes": [
                        {"name": "gen_ai.operation.name", "value": "execute_tool"},
                        {"name": "gen_ai.tool.call.id", "value": ""},
                        {
                            "name": "amund.custom",
                            "value": "x",
                            "live_check_result": {
                                "all_advice": [
                                    {"id": "not_stable"},
                                    {"id": "custom_flag"},
                                ]
                            },
                        },
                    ],
                }
            }
        ],
    }
    md = report.build_report(
        data,
        weaver_version="v0.30.0",
        semconv_version="v1.41.0",
        label="amund-sdk-python",
    )
    assert "Flagged Advice (excl. not_stable)" in md
    assert "### Registry Attributes Arrived" in md
    assert "`gen_ai.operation.name`" in md
    assert "### Next Steps" in md
    assert "static fixture spans" in md
    # Empty string tool call id must be ignored, triggering Missing Expected.
    assert "`gen_ai.tool.call.id`" in md
    row = next(line for line in md.splitlines() if "execute_tool fetch" in line)
    assert "`amund.custom` (custom_flag)" in row
    assert "not_stable" not in row


def test_md_cell_escapes_special_chars() -> None:
    data = {
        "statistics": {},
        "samples": [
            {
                "span": {
                    "name": "bad|span\n`x`<script>",
                    "attributes": [],
                }
            }
        ],
    }
    md = report.build_report(
        data,
        weaver_version="v0.30.0",
        semconv_version="v1.41.0",
        label="lbl|with\n`chars`<b>",
    )
    assert "bad\\|span \\`x\\`&lt;script&gt;" in md
    assert "lbl\\|with \\`chars\\`&lt;b&gt;" in md


def test_main_handles_missing_malformed_and_non_dict_json(
    tmp_path: Path, capsys
) -> None:
    missing = tmp_path / "missing.json"
    rc = report.main(
        [str(missing), "--weaver-version", "v0.30.0", "--semconv-version", "v1.41.0"]
    )
    assert rc != 0
    assert "error:" in capsys.readouterr().err

    malformed = tmp_path / "bad.json"
    malformed.write_text("{not json", encoding="utf-8")
    rc = report.main(
        [str(malformed), "--weaver-version", "v0.30.0", "--semconv-version", "v1.41.0"]
    )
    assert rc != 0
    assert "error:" in capsys.readouterr().err

    list_json = tmp_path / "list.json"
    list_json.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    rc = report.main(
        [str(list_json), "--weaver-version", "v0.30.0", "--semconv-version", "v1.41.0"]
    )
    assert rc != 0
    assert "expected top-level JSON object" in capsys.readouterr().err


def test_main_handles_invalid_utf8_bytes(tmp_path: Path, capsys) -> None:
    bad_utf8 = tmp_path / "bad_utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x01")
    rc = report.main(
        [str(bad_utf8), "--weaver-version", "v0.30.0", "--semconv-version", "v1.41.0"]
    )
    err = capsys.readouterr().err
    assert rc == 1
    assert "error:" in err
    assert "Traceback" not in err
