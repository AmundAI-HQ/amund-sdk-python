"""Azure calls through the HTTP client ``openai`` builds for itself.

``test_openai_azure.py`` passes in an ``httpx`` client, so it never saw that
openai 3.x uses ``httpx2``: 0.10.0 to 0.12.0 attached a sync response hook to its
async client, and every async Azure call raised ``TypeError`` in the customer's
app. CI runs this file on openai 2.x (the lock) and 3.x.
"""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator

openai = pytest.importorskip("openai")

from amund import tracing  # noqa: E402
from amund.adapters import openai as av_openai  # noqa: E402

_SERVED = "gpt-4.1-mini-2025-04-14"
_CHAT = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "created": 0,
    "model": "my-deployment",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "Hello"},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
}


@pytest.fixture(autouse=True)
def _installed() -> Iterator[None]:
    token = tracing._active_trace.set(None)
    av_openai.uninstall()
    av_openai.install()
    try:
        yield
    finally:
        av_openai.uninstall()
        tracing._active_trace.reset(token)


@pytest.fixture
def azure() -> Iterator[tuple[str, dict[str, int]]]:
    """A local stand-in for Azure; set ``reply["status"]`` to pick the answer."""
    reply = {"status": 200}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("content-length", 0)))
            ok = reply["status"] == 200
            body = json.dumps(
                _CHAT if ok else {"error": {"code": "401", "message": "Access denied"}}
            ).encode()
            self.send_response(reply["status"])
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.send_header("x-ms-served-model", _SERVED)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", reply
    server.shutdown()
    server.server_close()


def _call(url: str, is_async: bool):  # noqa: ANN202
    kw = {
        "azure_endpoint": url,
        "api_key": "test",  # pragma: allowlist secret
        "api_version": "2025-04-01-preview",
        "max_retries": 0,
    }
    request = {
        "model": "my-deployment",
        "messages": [{"role": "user", "content": "hi"}],
    }
    if not is_async:
        with openai.AzureOpenAI(**kw) as client:
            return client.chat.completions.create(**request)

    async def run():  # noqa: ANN202
        async with openai.AsyncAzureOpenAI(**kw) as client:
            return await client.chat.completions.create(**request)

    return asyncio.run(run())


@pytest.mark.parametrize("is_async", [True, False])
def test_call_succeeds_and_records_the_served_model(azure, is_async):
    url, _ = azure
    assert _call(url, is_async).choices[0].message.content == "Hello"
    trace = tracing._get_last_trace()
    assert trace is not None
    assert [s["model"] for s in trace["spans"] if s["type"] == "llm"] == [_SERVED]


@pytest.mark.parametrize("is_async", [True, False])
def test_the_customer_sees_azures_own_error(azure, is_async):
    url, reply = azure
    reply["status"] = 401
    with pytest.raises(openai.AuthenticationError):
        _call(url, is_async)
