"""Flagged capture of MCP structuredContent, task handles, and ``_meta.traceparent``.

Implements amund-agile#623 / claims-ledger spec §3.1, §8, and §9:

- **Off by default.** Enable via ``AMUND_CAPTURE_MCP_STRUCTURED_CONTENT=true`` or
  ``amund.init(capture_mcp_structured_content=True)``.
- **Edge redaction.** All captured JSON payloads (``structuredContent`` and task
  ``arguments``) pass through the active SDK :class:`RedactionConfig` before
  export. When no client has been initialized, a default enabled config is used
  so secrets are still scrubbed at the SDK edge.
- **Size caps and schema validation.** Serialized JSON is capped at
  ``DEFAULT_MAX_MCP_BYTES`` UTF-8 bytes (configurable via ``max_bytes``).
  ``task_id`` is validated as an opaque ID (length + charset; URLs and SSRF
  schemes rejected). ``_meta.traceparent`` is validated with OTel's W3C
  ``TraceContextTextMapPropagator`` via :func:`amund.propagation.extract_traceparent`.
- **Inert data.** Captured strings are stored as plain serialized JSON strings;
  task status is recorded for audit only and never implies success server-side.
"""

from __future__ import annotations

import json
import re
from typing import Any

from amund._internal import env as _env
from amund._internal.errors import absorb_errors
from amund._internal.redaction import RedactionConfig
from amund.propagation import W3C_TRACEPARENT_HEADER, extract_traceparent

#: Span metadata / attribute keys shared across Python SDK, TS SDK, and API.
MCP_STRUCTURED_CONTENT_ATTR = "mcp.structured_content"
MCP_TASK_ID_ATTR = "mcp.task.id"
MCP_TASK_STATUS_ATTR = "mcp.task.status"
MCP_TASK_STATUS_AT_ATTR = "mcp.task.status_at"
MCP_TASK_ARGUMENTS_ATTR = "mcp.task.arguments"
MCP_TRACEPARENT_ATTR = "mcp.meta.traceparent"
MCP_CAPTURE_TRUNCATED_ATTR = "mcp.capture.truncated"

#: Default UTF-8 byte cap for serialized ``structuredContent`` and task ``arguments``.
DEFAULT_MAX_MCP_BYTES: int = 16_384
#: Maximum length for an opaque MCP ``task_id``.
MAX_MCP_TASK_ID_LEN: int = 128
#: Maximum length for task ``status`` and ``status_at`` strings.
MAX_MCP_STATUS_LEN: int = 64
MAX_MCP_STATUS_AT_LEN: int = 64

_TRUNCATED_SUFFIX = "...[truncated]"
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_URL_SCHEME_RE = re.compile(
    r"^(?:https?|ftp|file|data|javascript|gopher|dict|ws|wss):", re.IGNORECASE
)

_DEFAULT_REDACTION_CONFIG: RedactionConfig = RedactionConfig.build(enabled=True)
_init_capture_mcp: bool | None = None


def set_capture_mcp_default(value: bool | None) -> None:
    """``init(capture_mcp_structured_content=...)`` hook; ``None`` leaves env decide."""
    global _init_capture_mcp  # noqa: PLW0603
    _init_capture_mcp = value


def is_mcp_capture_enabled() -> bool:
    """Return True iff MCP structured-content capture is explicitly enabled.

    Off by default (spec §2.1, §9). Explicit ``init()`` override wins over
    ``AMUND_CAPTURE_MCP_STRUCTURED_CONTENT``.
    """
    if _init_capture_mcp is not None:
        return bool(_init_capture_mcp)
    return _env.is_mcp_structured_content_enabled()


def validate_task_id(value: Any) -> str | None:
    """Validate an MCP ``task_id`` as an opaque identifier.

    Rejects non-strings, empty strings, values longer than ``MAX_MCP_TASK_ID_LEN``,
    URLs (any ``scheme:`` or ``://``), path separators, whitespace, and control
    characters. Returns the stripped string or ``None`` if invalid.
    """
    if not isinstance(value, str):
        return None
    if not value or len(value) > MAX_MCP_TASK_ID_LEN:
        return None
    if "://" in value or _URL_SCHEME_RE.match(value):
        return None
    if not _TASK_ID_RE.match(value):
        return None
    return value


def extract_mcp_traceparent(meta: Any) -> str | None:
    """Extract and validate a W3C ``traceparent`` from MCP ``_meta``.

    Returns the exact validated ``traceparent`` header string (for round-trip
    joining), or ``None`` if missing or invalid.
    """
    if not isinstance(meta, dict):
        return None
    raw: Any = None
    for key, val in meta.items():
        if str(key).lower() == W3C_TRACEPARENT_HEADER:
            raw = val
            break
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if extract_traceparent({W3C_TRACEPARENT_HEADER: cleaned}) is None:
        return None
    return cleaned


def _truncate_utf8(text: str, max_bytes: int) -> tuple[str, bool]:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False
    suffix_bytes = _TRUNCATED_SUFFIX.encode("utf-8")
    if max_bytes <= len(suffix_bytes):
        return encoded[:max_bytes].decode("utf-8", errors="ignore"), True
    budget = max_bytes - len(suffix_bytes)
    head = encoded[:budget].decode("utf-8", errors="ignore")
    return head + _TRUNCATED_SUFFIX, True


def _resolve_redaction_config(explicit: RedactionConfig | None) -> RedactionConfig:
    if explicit is not None:
        return explicit
    try:
        from amund import tracing  # noqa: PLC0415

        active = tracing._redaction_config  # noqa: SLF001
        if active is not None and (active.enabled or active.extra_patterns):
            return active
    except Exception:  # noqa: BLE001
        pass
    return _DEFAULT_REDACTION_CONFIG


def _is_valid_structured_value(value: Any) -> bool:
    return isinstance(value, (dict, list, str, int, float, bool))


def _serialize_redacted(
    value: Any,
    *,
    redaction_config: RedactionConfig,
    max_bytes: int,
) -> tuple[str, bool]:
    redacted = redaction_config.redact_value(value)
    serialized = json.dumps(
        redacted, sort_keys=True, separators=(",", ":"), default=str
    )
    # Run string-level redaction on the serialized JSON so key-context patterns
    # (``secret_assignment``: ``"password":"..."``) also fire on dict entries.
    serialized = redaction_config.redact_string(serialized)
    return _truncate_utf8(serialized, max_bytes)


def _extract_attr(obj: Any, *names: str) -> Any:
    if isinstance(obj, dict):
        for name in names:
            if name in obj:
                return obj[name]
        return None
    for name in names:
        if hasattr(obj, name):
            return getattr(obj, name)
    return None


@absorb_errors(fingerprint="amund.mcp_capture.capture_mcp_tool_result")
def capture_mcp_tool_result(
    result: Any,
    *,
    task_arguments: Any = None,
    span_metadata: dict[str, Any] | None = None,
    max_bytes: int = DEFAULT_MAX_MCP_BYTES,
    redaction_config: RedactionConfig | None = None,
) -> dict[str, Any]:
    """Capture MCP ``structuredContent``, task handle, and ``_meta.traceparent``.

    Returns a flat dict of validated, redacted, size-capped ``mcp.*`` attributes.
    When the capture flag is off (the default), returns ``{}`` without inspecting
    the payload. When ``span_metadata`` is provided, the captured attributes are
    also written into it (without overwriting unrelated keys).

    Never raises; invalid fields are silently dropped so tool calls are never
    disrupted.
    """
    if not is_mcp_capture_enabled():
        return {}

    effective_max = (
        max_bytes
        if isinstance(max_bytes, int) and max_bytes > 0
        else DEFAULT_MAX_MCP_BYTES
    )
    config = _resolve_redaction_config(redaction_config)
    captured: dict[str, Any] = {}
    truncated = False

    # 1. MCP structuredContent
    structured = _extract_attr(result, "structuredContent", "structured_content")
    if structured is not None and _is_valid_structured_value(structured):
        text, was_trunc = _serialize_redacted(
            structured, redaction_config=config, max_bytes=effective_max
        )
        captured[MCP_STRUCTURED_CONTENT_ATTR] = text
        truncated = truncated or was_trunc

    # 2. Task handle: task_id, status, status_at, arguments
    task_obj = _extract_attr(result, "task")
    raw_task_id = (
        _extract_attr(task_obj, "task_id", "taskId", "id")
        if task_obj is not None
        else None
    )
    if raw_task_id is None:
        raw_task_id = _extract_attr(result, "task_id", "taskId")
    task_id = validate_task_id(raw_task_id)
    if task_id is not None:
        captured[MCP_TASK_ID_ATTR] = task_id

    raw_status = _extract_attr(task_obj, "status") if task_obj is not None else None
    if raw_status is None:
        raw_status = _extract_attr(result, "status")
    if task_id is not None and isinstance(raw_status, str) and raw_status.strip():
        captured[MCP_TASK_STATUS_ATTR] = raw_status.strip()[:MAX_MCP_STATUS_LEN]

    raw_status_at = (
        _extract_attr(task_obj, "status_at", "statusAt")
        if task_obj is not None
        else None
    )
    if raw_status_at is None:
        raw_status_at = _extract_attr(result, "status_at", "statusAt")
    if task_id is not None and isinstance(raw_status_at, str) and raw_status_at.strip():
        captured[MCP_TASK_STATUS_AT_ATTR] = raw_status_at.strip()[
            :MAX_MCP_STATUS_AT_LEN
        ]

    raw_args = task_arguments
    if raw_args is None and task_obj is not None:
        raw_args = _extract_attr(task_obj, "arguments")
    if raw_args is None:
        raw_args = _extract_attr(result, "arguments")
    if raw_args is not None and _is_valid_structured_value(raw_args):
        text, was_trunc = _serialize_redacted(
            raw_args, redaction_config=config, max_bytes=effective_max
        )
        captured[MCP_TASK_ARGUMENTS_ATTR] = text
        truncated = truncated or was_trunc

    # 3. W3C traceparent from MCP _meta
    meta = _extract_attr(result, "_meta", "meta")
    if isinstance(meta, dict):
        traceparent = extract_mcp_traceparent(meta)
        if traceparent is not None:
            captured[MCP_TRACEPARENT_ATTR] = traceparent

    if truncated:
        captured[MCP_CAPTURE_TRUNCATED_ATTR] = True

    if span_metadata is not None and captured:
        span_metadata.update(captured)

    return captured


def _reset_for_testing() -> None:
    """Reset module-level init override (tests only)."""
    global _init_capture_mcp  # noqa: PLW0603
    _init_capture_mcp = None


__all__ = [
    "DEFAULT_MAX_MCP_BYTES",
    "MAX_MCP_STATUS_AT_LEN",
    "MAX_MCP_STATUS_LEN",
    "MAX_MCP_TASK_ID_LEN",
    "MCP_CAPTURE_TRUNCATED_ATTR",
    "MCP_STRUCTURED_CONTENT_ATTR",
    "MCP_TASK_ARGUMENTS_ATTR",
    "MCP_TASK_ID_ATTR",
    "MCP_TASK_STATUS_AT_ATTR",
    "MCP_TASK_STATUS_ATTR",
    "MCP_TRACEPARENT_ATTR",
    "capture_mcp_tool_result",
    "extract_mcp_traceparent",
    "is_mcp_capture_enabled",
    "set_capture_mcp_default",
    "validate_task_id",
]
