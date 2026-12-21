"""Tests for direct vector-store HTTP capture (amund-agile#576)."""

from __future__ import annotations

import http.server
import json
import socketserver
import threading
import uuid
from typing import Any

import httpx
import pytest
import requests
import urllib3

from amund.adapters.langchain import AmundCallbackHandler
from amund.adapters.langgraph import LangGraphCallbackHandler
from amund.data.compat import get_library_status, load_manifest
from amund.infra_capture import disable_http_capture, enable_http_capture
from amund.instrumentation.http_classifier import classify_http_span
from amund.tracing import _get_last_trace, run


class _VectorStoreHandler(http.server.BaseHTTPRequestHandler):
    """Minimal local HTTP server mimicking Qdrant, Chroma, and Pinecone REST."""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _respond(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length:
            self.rfile.read(length)
        if "fail=1" in self.path or self.headers.get("X-Force-Fail") == "1":
            body = json.dumps({"error": "upstream unavailable"}).encode()
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = json.dumps({"status": "ok", "results": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = _respond
    do_PUT = _respond
    do_GET = _respond


@pytest.fixture()
def local_store_server():
    with socketserver.TCPServer(("127.0.0.1", 0), _VectorStoreHandler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{port}", port
        finally:
            httpd.shutdown()


@pytest.fixture(autouse=True)
def _enable_capture():
    enable_http_capture()
    try:
        yield
    finally:
        disable_http_capture()


def test_classifier_strips_port_and_query_string() -> None:
    assert (
        classify_http_span("localhost:6333", "/collections/docs/points/query?wait=true")
        == "retrieval"
    )
    assert (
        classify_http_span("127.0.0.1:6333", "/collections/docs/points?wait=true")
        == "store"
    )
    assert (
        classify_http_span(
            "localhost:8000",
            "/api/v2/tenants/default/databases/default/collections/c1/query?include=docs",
        )
        == "retrieval"
    )
    assert (
        classify_http_span(
            "127.0.0.1:8000",
            "/api/v2/tenants/default/databases/default/collections/c1/upsert",
        )
        == "store"
    )
    assert (
        classify_http_span("idx.svc.pinecone.io:443", "/records/namespaces/ns1/search")
        == "retrieval"
    )
    assert (
        classify_http_span("idx.svc.pinecone.io", "/records/namespaces/ns1/upsert")
        == "store"
    )


def test_qdrant_http_query_write_and_failure(local_store_server) -> None:
    base_url, _ = local_store_server
    query_text = "PRIVATE_CUSTOMER_QUERY_TEXT"
    auth_header_value = "synthetic-header-value"

    with run("qdrant-test"), httpx.Client() as client:
        r1 = client.post(
            f"{base_url}/collections/docs/points/query",
            json={"query": [0.1, 0.2], "text": query_text},
            headers={"api-key": auth_header_value},
        )
        assert r1.status_code == 200
        r2 = client.put(
            f"{base_url}/collections/docs/points?wait=true",
            json={
                "points": [
                    {
                        "id": 1,
                        "vector": [0.1, 0.2],
                        "payload": {"doc": query_text},
                    }
                ]
            },
            headers={"api-key": auth_header_value},
        )
        assert r2.status_code == 200
        r3 = client.post(
            f"{base_url}/collections/docs/points/search?fail=1",
            json={"vector": [0.1, 0.2]},
        )
        assert r3.status_code == 500

    trace = _get_last_trace()
    spans = trace["spans"]
    ret_spans = [s for s in spans if s["type"] == "retriever"]
    mem_spans = [s for s in spans if s["type"] == "memory"]
    assert len(ret_spans) == 2
    assert len(mem_spans) == 1
    assert ret_spans[0]["metadata"]["memory_type"] == "retrieval"
    assert ret_spans[0]["metadata"]["memory_op_type"] == "retrieve"
    assert ret_spans[0]["duration_ms"] is not None
    assert ret_spans[1]["status"] == "failed"
    assert ret_spans[1]["metadata"]["http.status_code"] == 500
    assert mem_spans[0]["metadata"]["memory_type"] == "store"
    assert mem_spans[0]["metadata"]["memory_op_type"] == "extract"

    # Never capture query text, documents, vectors, or API keys
    serialized = json.dumps(spans)
    assert query_text not in serialized
    assert auth_header_value not in serialized


def test_chroma_http_query_write_and_failure(local_store_server) -> None:
    base_url, _ = local_store_server
    with run("chroma-test"), httpx.Client() as client:
        r1 = client.post(
            f"{base_url}/api/v2/tenants/default/databases/default/collections/kb/query",
            json={"query_texts": ["sensitive question"]},
        )
        assert r1.status_code == 200
        r2 = client.post(
            f"{base_url}/api/v2/tenants/default/databases/default/collections/kb/add",
            json={"documents": ["sensitive doc"]},
        )
        assert r2.status_code == 200
        r3 = client.post(
            f"{base_url}/api/v2/tenants/default/databases/default/collections/kb/query?fail=1",
            json={"query_texts": ["will fail"]},
        )
        assert r3.status_code == 500

    spans = _get_last_trace()["spans"]
    ret_spans = [s for s in spans if s["type"] == "retriever"]
    mem_spans = [s for s in spans if s["type"] == "memory"]
    assert len(ret_spans) == 2
    assert len(mem_spans) == 1
    assert ret_spans[1]["status"] == "failed"


def test_urllib3_direct_and_requests_no_double_capture(local_store_server) -> None:
    """urllib3 direct calls (used by pinecone >=3.0) are captured once, and requests
    (which delegates to urllib3) is NOT double-captured."""
    base_url, port = local_store_server
    pool = urllib3.HTTPConnectionPool("127.0.0.1", port=port)

    with run("urllib3-and-requests"):
        resp = pool.urlopen("POST", "/collections/kb/points/query", body=b"{}")
        assert resp.status == 200
        r2 = requests.post(
            f"{base_url}/api/v1/collections/kb/upsert", json={}, timeout=5
        )
        assert r2.status_code == 200

    spans = _get_last_trace()["spans"]
    ret_spans = [s for s in spans if s["type"] == "retriever"]
    mem_spans = [s for s in spans if s["type"] == "memory"]
    http_spans = [s for s in spans if s["type"] == "http"]
    assert len(ret_spans) == 1
    assert len(mem_spans) == 1
    assert len(http_spans) == 0


def test_langchain_and_langgraph_retriever_recorded_once(local_store_server) -> None:
    """Vector-store query inside LangChain/LangGraph retriever is recorded once."""
    base_url, _ = local_store_server
    lc_handler = AmundCallbackHandler()
    lg_handler = LangGraphCallbackHandler()

    with run("framework-dedup"):
        lc_run_id = uuid.uuid4()
        lc_handler.on_retriever_start(
            {"id": ["QdrantRetriever"]}, "hello", run_id=lc_run_id
        )
        with httpx.Client() as client:
            client.post(f"{base_url}/collections/kb/points/query", json={})
        lc_handler.on_retriever_end([], run_id=lc_run_id)

        lg_run_id = uuid.uuid4()
        lg_handler.on_retriever_start(
            {"id": ["ChromaRetriever"]}, "world", run_id=lg_run_id
        )
        with httpx.Client() as client:
            client.post(
                f"{base_url}/api/v2/tenants/default/databases/default/collections/kb/query",
                json={},
            )
        lg_handler.on_retriever_end([], run_id=lg_run_id)

    spans = _get_last_trace()["spans"]
    vec_spans = [s for s in spans if s["type"] in ("retriever", "memory")]
    assert len(vec_spans) == 2


def test_capture_failure_never_breaks_customer_call(
    local_store_server, monkeypatch
) -> None:
    base_url, _ = local_store_server
    monkeypatch.setattr(
        "amund.instrumentation.http_classifier.classify_http_span",
        lambda host, path: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    with run("failure-isolation"), httpx.Client() as client:
        resp = client.post(f"{base_url}/collections/kb/points/query", json={})
        assert resp.status_code == 200


def test_compat_manifest_matches_capture_support() -> None:
    manifest = load_manifest()
    assert get_library_status("qdrant-client", "1.12.0")["status"] == "partial"
    assert get_library_status("pinecone", "5.0.0")["status"] == "partial"
    assert get_library_status("chromadb", "0.5.3")["status"] == "partial"
    assert get_library_status("weaviate-client", "4.9.0")["status"] == "unsupported"
    for lib in ("mem0ai", "mem0"):
        assert manifest[lib]["adapters"][0]["status"] == "unsupported"


def test_failing_vector_store_call_never_records_url_path_or_query_secrets(
    monkeypatch,
) -> None:
    """Privacy audit: a failing direct vector-store call must record only the
    exception class name, never raw exception text containing URL path or query
    secrets (even when AMUND_CAPTURE_HTTP_PATHS/URLS are enabled, query strings
    must never appear)."""
    path_secret = "canary-vec-path-secret-8a1f"  # pragma: allowlist secret
    query_secret = "canary-vec-query-secret-4c9e"  # pragma: allowlist secret
    failing_url = (
        f"https://cluster.example.qdrant.io/collections/{path_secret}"
        f"/points/query?api_key={query_secret}"
    )

    for var in ("AMUND_CAPTURE_HTTP_PATHS", "AMUND_CAPTURE_HTTP_URLS"):
        monkeypatch.delenv(var, raising=False)

    def _httpx_fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    class _RequestsFailAdapter(requests.adapters.BaseAdapter):
        def send(self, request, **kwargs):  # type: ignore[no-untyped-def]
            raise requests.ConnectionError(f"connection failed for url: {request.url}")

        def close(self):  # type: ignore[no-untyped-def]
            return None

    with run("vec-privacy-default"):
        with (
            httpx.Client(transport=httpx.MockTransport(_httpx_fail)) as client,
            pytest.raises(httpx.ConnectError),
        ):
            client.post(failing_url, json={"vector": [0.1, 0.2]})

        session = requests.Session()
        session.mount("https://cluster.example.qdrant.io", _RequestsFailAdapter())
        with pytest.raises(requests.ConnectionError):
            session.post(failing_url, json={"vector": [0.1, 0.2]})

    spans = _get_last_trace()["spans"]
    ret_spans = [s for s in spans if s["type"] == "retriever"]
    assert len(ret_spans) == 2
    assert ret_spans[0]["status"] == "failed"
    assert ret_spans[0]["error_message"] == "ConnectError"
    assert ret_spans[1]["status"] == "failed"
    assert ret_spans[1]["error_message"] == "ConnectionError"

    serialized = json.dumps(spans)
    assert path_secret not in serialized
    assert query_secret not in serialized

    # Even with path and URL capture opted in, the query secret and raw
    # exception text must never be recorded.
    monkeypatch.setenv("AMUND_CAPTURE_HTTP_PATHS", "1")
    monkeypatch.setenv("AMUND_CAPTURE_HTTP_URLS", "1")
    with (
        run("vec-privacy-paths-on"),
        httpx.Client(transport=httpx.MockTransport(_httpx_fail)) as client,
        pytest.raises(httpx.ConnectError),
    ):
        client.post(failing_url, json={"vector": [0.1, 0.2]})

    opt_in_spans = _get_last_trace()["spans"]
    opt_in_ret = [s for s in opt_in_spans if s["type"] == "retriever"]
    assert len(opt_in_ret) == 1
    assert opt_in_ret[0]["status"] == "failed"
    assert opt_in_ret[0]["error_message"] == "ConnectError"
    assert query_secret not in json.dumps(opt_in_spans)
    assert path_secret in opt_in_ret[0]["metadata"]["url.path"]
    assert query_secret not in opt_in_ret[0]["metadata"]["url.full"]
