"""Backend record-outcome reporting and REST base URL derivation.

Provides ``amund.record_outcome_by_key`` and ``derive_rest_base_url``.

Calls ``POST /api/v1/outcomes/by-key`` with ``Authorization: Bearer <AMUND_API_KEY>``,
chunking batches to at most 100 events per request (matching the API's
``MAX_EVENTS_PER_CALL`` limit in ``attribution_schemas.py``).

Every serialized event carries ``source`` (defaulting to ``"sdk_by_key"``) so
audit trails distinguish SDK by-key reports from external webhooks.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

from amund._internal.answers import NotAnAmundAnswerError, not_an_amund_answer
from amund._version import __version__
from amund.transport import _backoff_delay, _parse_retry_after

logger = logging.getLogger("amund")

#: Indirection so tests can stub the retry wait without patching time.sleep.
_sleep = time.sleep

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

#: API limit per ``POST /api/v1/outcomes/by-key`` request.
MAX_OUTCOME_EVENTS_PER_BATCH = 100

#: Default ``source`` tag distinguishing SDK by-key reports from external webhooks.
DEFAULT_OUTCOME_SOURCE = "sdk_by_key"

#: Default per-request HTTP timeout in seconds.
DEFAULT_OUTCOME_TIMEOUT_SECONDS = 10.0

_OUTCOMES_BY_KEY_PATH = "/api/v1/outcomes/by-key"

#: Total attempts per by-key POST (first try plus retries).
_MAX_POST_ATTEMPTS = 3

#: Upper bound on total time spent sleeping between retries of one POST.
_RETRY_SLEEP_BUDGET_SECONDS = 4.5

#: Cap on a single ``Retry-After`` wait (the transport's own cap is longer).
_RETRY_AFTER_MAX_SECONDS = 2.0

#: How much of an error response body is logged.
_LOG_BODY_CHARS = 200

#: Known ingest path suffixes stripped when deriving the REST base URL (longest first).
_KNOWN_INGEST_SUFFIXES: tuple[str, ...] = (
    "/api/v1/otlp/v1/traces",
    "/api/v1/traces/batch",
    "/api/v1/traces",
    "/api/v1/logs/ingest",
    "/api/v1/logs",
    "/api/v1",
    "/otlp/v1/traces",
    "/traces/batch",
    "/v1/traces",
    "/traces",
)


def derive_rest_base_url(endpoint: str) -> str:
    """Derive the REST API base URL (origin + any proxy prefix, no trailing slash)
    from ``AMUND_ENDPOINT`` or an explicit ``endpoint``.

    Handles full ingest URLs (``/api/v1/traces/batch``, ``/api/v1/otlp/v1/traces``,
    ``/traces/batch``, ``/v1/traces``), bare origins (``https://api.amundai.com``),
    and reverse-proxy prefixes (``https://proxy.example.com/amund/api/v1/traces/batch``).
    """
    trimmed = endpoint.strip() if isinstance(endpoint, str) else ""
    if not trimmed:
        raise ValueError("amund: endpoint must be a non-empty URL")
    parts = urlsplit(trimmed)
    if not parts.scheme or not parts.netloc:
        raise ValueError(f"amund: invalid endpoint URL: {endpoint!r}")

    path = parts.path.rstrip("/")
    stripped = True
    while stripped and path:
        stripped = False
        lower = path.lower()
        for suffix in _KNOWN_INGEST_SUFFIXES:
            if lower.endswith(suffix):
                path = path[: len(path) - len(suffix)].rstrip("/")
                stripped = True
                break

    return f"{parts.scheme}://{parts.netloc}{path}"


def _serialize_timestamp(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _serialize_observation(obs: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if obs is None:
        return None
    out: dict[str, Any] = {}
    if "complete" in obs and obs["complete"] is not None:
        out["complete"] = bool(obs["complete"])
    if "healthy" in obs and obs["healthy"] is not None:
        out["healthy"] = bool(obs["healthy"])
    watermark = _serialize_timestamp(obs.get("watermark"))
    if watermark is not None:
        out["watermark"] = watermark
    return out


def _serialize_state(
    state: Mapping[str, Any] | None, *, default_source: str = DEFAULT_OUTCOME_SOURCE
) -> dict[str, Any] | None:
    if state is None:
        return None
    record_state = state.get("record_state", state.get("recordState"))
    state_occurred_at = _serialize_timestamp(
        state.get("state_occurred_at", state.get("stateOccurredAt"))
    )
    source_event_id = state.get("source_event_id", state.get("sourceEventId"))
    source_sequence = state.get("source_sequence", state.get("sourceSequence"))

    out: dict[str, Any] = {
        "source": state.get("source") or default_source,
    }
    if record_state is not None:
        out["record_state"] = record_state
    if state_occurred_at is not None:
        out["state_occurred_at"] = state_occurred_at
    if source_event_id is not None:
        out["source_event_id"] = source_event_id
    if source_sequence is not None:
        out["source_sequence"] = source_sequence
    obs = _serialize_observation(state.get("observation"))
    if obs is not None:
        out["observation"] = obs
    return out


def serialize_outcome_event(
    event: Mapping[str, Any], *, default_source: str = DEFAULT_OUTCOME_SOURCE
) -> dict[str, Any]:
    """Serialize one outcome event mapping to the API's wire shape."""
    key_type = event.get("key_type", event.get("keyType"))
    key_value = event.get("key_value", event.get("keyValue"))
    occurred_at = _serialize_timestamp(
        event.get("occurred_at", event.get("occurredAt"))
    )
    event_id = event.get("event_id", event.get("eventId"))
    state = _serialize_state(event.get("state"), default_source=default_source)

    wire: dict[str, Any] = {
        "key_type": key_type,
        "key_value": key_value,
        "source": event.get("source") or default_source,
    }
    if "success" in event and event["success"] is not None:
        wire["success"] = event["success"]
    if "outcome" in event and event["outcome"] is not None:
        wire["outcome"] = event["outcome"]
    if occurred_at is not None:
        wire["occurred_at"] = occurred_at
    if event_id is not None:
        wire["event_id"] = event_id
    if state is not None:
        wire["state"] = state
    return wire


def _is_retryable_status(status: int) -> bool:
    return status == 429 or status >= 500


def _post_with_retry(
    client: httpx.Client,
    url: str,
    body: dict[str, Any],
    headers: dict[str, str],
) -> httpx.Response:
    """POST once, retrying transient failures; return the 2xx response.

    Retries 5xx, 429 (honouring a capped ``Retry-After``) and transport
    errors, up to ``_MAX_POST_ATTEMPTS`` attempts and a total sleep budget of
    ``_RETRY_SLEEP_BUDGET_SECONDS``. Other 4xx, redirects and web pages are never
    retried. On final failure the status and the first 200 characters of the body
    are logged and the error is raised. Safe because every event carries a fixed
    ``event_id`` the server dedups on.
    """
    slept = 0.0
    for attempt in range(1, _MAX_POST_ATTEMPTS + 1):
        retry_after: float | None = None
        try:
            resp = client.post(url, json=body, headers=headers)
        except httpx.TransportError as exc:
            if attempt >= _MAX_POST_ATTEMPTS:
                logger.warning(
                    "amund: record_outcome_by_key failed after %d attempts: %s",
                    attempt,
                    exc,
                )
                raise
        else:
            misdirected = not_an_amund_answer(resp.status_code, resp.headers)
            if misdirected is not None:
                # Logged once, by the caller's absorb_errors.
                raise NotAnAmundAnswerError(
                    f"{misdirected}. This request was not saved."
                )
            if resp.is_success:
                return resp
            if not _is_retryable_status(resp.status_code) or (
                attempt >= _MAX_POST_ATTEMPTS
            ):
                logger.warning(
                    "amund: record_outcome_by_key got HTTP %d after %d attempt(s): %s",
                    resp.status_code,
                    attempt,
                    resp.text[:_LOG_BODY_CHARS],
                )
                resp.raise_for_status()
            if resp.status_code == 429:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
        delay = _backoff_delay(attempt)
        if retry_after is not None:
            delay = max(delay, min(retry_after, _RETRY_AFTER_MAX_SECONDS))
        delay = min(delay, _RETRY_SLEEP_BUDGET_SECONDS - slept)
        if delay > 0:
            _sleep(delay)
            slept += delay
    raise AssertionError("unreachable")  # pragma: no cover


def _with_event_id(event: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy of ``event`` with an ``event_id`` (generated if missing)."""
    out = dict(event)
    existing = out.get("event_id", out.get("eventId"))
    if existing is None or (isinstance(existing, str) and not existing.strip()):
        out.pop("eventId", None)
        out["event_id"] = uuid.uuid4().hex
    return out


def send_record_outcomes_by_key(
    *,
    endpoint: str,
    api_key: str,
    single_event: Mapping[str, Any] | None = None,
    events: Sequence[Mapping[str, Any]] | None = None,
    dry_run: bool = False,
    timeout: float = DEFAULT_OUTCOME_TIMEOUT_SECONDS,
    default_source: str = DEFAULT_OUTCOME_SOURCE,
) -> dict[str, Any]:
    """Execute one or more ``POST /api/v1/outcomes/by-key`` requests.

    Chunking: when ``events`` is given, batches are split into chunks of at
    most :data:`MAX_OUTCOME_EVENTS_PER_BATCH` (100) events per request and
    their ``results`` lists are merged in order.

    Every event gets an ``event_id`` (a random UUID hex, 32 chars; the API
    allows up to 128) before chunking, so a retried request replays the same
    ids and the server dedups. Transient errors are retried per request; see
    :func:`_post_with_retry`.
    """
    url = f"{derive_rest_base_url(endpoint)}{_OUTCOMES_BY_KEY_PATH}"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": f"amund-python/{__version__}",
    }

    if events is not None:
        event_list = [_with_event_id(ev) for ev in events]
        if not event_list:
            return {"results": []}
        all_results: list[dict[str, Any]] = []
        with httpx.Client(timeout=timeout) as client:
            for offset in range(0, len(event_list), MAX_OUTCOME_EVENTS_PER_BATCH):
                chunk = [
                    serialize_outcome_event(ev, default_source=default_source)
                    for ev in event_list[offset : offset + MAX_OUTCOME_EVENTS_PER_BATCH]
                ]
                body: dict[str, Any] = {"events": chunk}
                if dry_run:
                    body["dry_run"] = True
                try:
                    resp = _post_with_retry(client, url, body, headers)
                except Exception:
                    if all_results:
                        logger.warning(
                            "amund: record_outcome_by_key batch failed; "
                            "%d of %d events were already written",
                            len(all_results),
                            len(event_list),
                        )
                    raise
                data = resp.json()
                chunk_results = data.get("results")
                if isinstance(chunk_results, list):
                    all_results.extend(chunk_results)
        return {"results": all_results}

    if single_event is None:
        raise ValueError("amund: provide either a single event or events=[...]")

    body = serialize_outcome_event(
        _with_event_id(single_event), default_source=default_source
    )
    if dry_run:
        body["dry_run"] = True
    with httpx.Client(timeout=timeout) as client:
        resp = _post_with_retry(client, url, body, headers)
        return dict(resp.json())
