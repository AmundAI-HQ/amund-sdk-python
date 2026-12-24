"""Answer the OTLP exporter's HTTP attempts without a network (MHQ-1922).

The stub is a ``requests`` transport adapter mounted on the session the
exporter sends through. Everything above it runs for real: the installed
version of the stock ``OTLPSpanExporter``, its retry loop, and Amund's
``_StatusRecordingSession``. Earlier tests replaced ``exporter._session``
instead, which only exists up to opentelemetry-exporter-otlp-proto-http 1.44,
so on 1.45 they silently stopped exercising the code under test.
"""

from __future__ import annotations

import gzip
from typing import TYPE_CHECKING, Any

import requests
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from requests.adapters import BaseAdapter

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

# (status, headers) for an answer, or None for a connection error.
Answer = tuple[int, dict[str, str]] | None


class _ScriptedAdapter(BaseAdapter):
    def __init__(self, answer: Callable[[], Answer]) -> None:
        super().__init__()
        self._answer = answer
        self.calls = 0

    def send(self, request: Any, **_kwargs: Any) -> requests.Response:  # type: ignore[override]
        self.calls += 1
        answer = self._answer()
        if answer is None:
            raise requests.exceptions.ConnectionError("no route to host")
        status, headers = answer
        response = requests.Response()
        response.status_code = status
        response.headers.update(headers)
        response.reason = "stub"
        response._content = b""
        response.url = request.url
        response.request = request
        return response

    def close(self) -> None:
        pass


def script_exporter(exporter: Any, answers: Sequence[Answer]) -> _ScriptedAdapter:
    """Make ``exporter``'s HTTP attempts answer ``answers`` in order.

    The last entry repeats once the list is used up, so ``[(401, {})]`` means
    "401 forever". Returns the adapter, whose ``calls`` counts attempts.
    """
    queue = list(answers)

    def _next() -> Answer:
        return queue.pop(0) if len(queue) > 1 else queue[0]

    adapter = _ScriptedAdapter(_next)
    session = exporter._amund_session
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return adapter


class WireSpan:
    """One span as decoded from an OTLP request body."""

    def __init__(self, span: Any) -> None:
        self.name: str = span.name
        self.trace_id: str = span.trace_id.hex()
        self.span_id: str = span.span_id.hex()
        self.parent_id: str = span.parent_span_id.hex()
        self.failed: bool = span.status.code == 2
        self.start_ns: int = span.start_time_unix_nano
        self.end_ns: int = span.end_time_unix_nano
        self.attrs: dict[str, Any] = {
            kv.key: getattr(kv.value, kv.value.WhichOneof("value") or "string_value")
            for kv in span.attributes
        }

    @property
    def run(self) -> dict[str, Any]:
        """Only the ``amund.run.*`` attributes."""
        return {k: v for k, v in self.attrs.items() if k.startswith("amund.run.")}

    @property
    def is_root(self) -> bool:
        """The server's root rule (``apps.evals.settling.is_root_span``)."""
        return (
            self.parent_id in ("", "0000000000000001")
            or self.attrs.get("amund.run.root") is True
        )


class OtlpWire(BaseAdapter):
    """Accepts every OTLP request and keeps the decoded spans, in order."""

    def __init__(self) -> None:
        super().__init__()
        self.spans: list[WireSpan] = []

    def send(self, request: Any, **_kwargs: Any) -> requests.Response:  # type: ignore[override]
        message = ExportTraceServiceRequest.FromString(gzip.decompress(request.body))
        self.spans.extend(
            WireSpan(span)
            for resource in message.resource_spans
            for scope in resource.scope_spans
            for span in scope.spans
        )
        response = requests.Response()
        response.status_code = 200
        response._content = b""
        response.url = request.url
        response.request = request
        return response

    def close(self) -> None:
        pass

    def attach(self, exporter: Any) -> None:
        session = exporter._amund_session
        session.mount("http://", self)
        session.mount("https://", self)

    def roots(self) -> list[WireSpan]:
        return [s for s in self.spans if s.is_root]

    def root(self) -> WireSpan:
        """The only root sent so far; fails if there is not exactly one."""
        roots = self.roots()
        assert len(roots) == 1, [(s.name, s.run) for s in roots]
        return roots[0]
