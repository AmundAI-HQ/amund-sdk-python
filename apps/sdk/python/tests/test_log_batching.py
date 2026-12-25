"""Log lines are sent in batches, and a refused one is reported."""

import json
import logging
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from amund import transport as transport_module
from amund.client import _Client
from amund.transport import BatchTransport


@pytest.fixture
def server():
    received: list[dict] = []
    answer = {"status": 200, "body": {}}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append({"path": self.path, "body": json.loads(body)})
            out = json.dumps(answer["body"]).encode()
            self.send_response(answer["status"])
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/api/v1/traces/batch", received, answer
    httpd.shutdown()


def _line(i):
    return {"logs": [{"body": f"line {i}"}]}


def test_steady_lines_share_requests(server):
    url, received, _ = server
    transport = BatchTransport(url, "k", flush_interval=0.5)
    try:
        for i in range(20):
            transport.track(_line(i))
            time.sleep(0.05)  # a steady logger: one line at a time for a second
        assert transport.flush(5)
    finally:
        transport.shutdown()
    lines = [entry["body"] for r in received for entry in r["body"]["logs"]]
    assert lines == [f"line {i}" for i in range(20)]
    assert len(received) <= 5


def test_flush_and_shutdown_do_not_wait_for_the_interval(server):
    url, received, _ = server
    transport = BatchTransport(url, "k", flush_interval=60, max_batch_size=10)
    time.sleep(0.2)  # the thread is now inside its 60 s wait
    for i in range(25):  # more than two batches
        transport.track(_line(i))
    started = time.monotonic()
    assert transport.flush(10)
    transport.track(_line(25))
    transport.shutdown()
    assert time.monotonic() - started < 5
    assert sum(len(r["body"]["logs"]) for r in received) == 26


def test_client_log_is_queued_and_a_refusal_is_reported(server, monkeypatch, caplog):
    url, received, answer = server
    monkeypatch.setattr(transport_module, "_MAX_SEND_ATTEMPTS", 1)
    answer["status"] = 429
    message = "Plan limit reached: 300 log and metric requests per minute."
    answer["body"] = {
        "error": {"code": "INGEST_ORG_RATE_LIMIT", "message": message, "details": {}}
    }
    client = _Client.__new__(_Client)
    client._transport = BatchTransport(url, "k", flush_interval=0.05)
    try:
        with caplog.at_level(logging.WARNING, logger="amund"):
            client.log(level="info", message="hello")
            assert client._transport.flush(5) is False
        stats = client._transport.delivery_stats()
        state = client._transport.quota_state()
    finally:
        client._transport.shutdown()
    assert received[0]["path"] == "/api/v1/logs/ingest"
    assert received[0]["body"]["logs"][0]["severity"] == "INFO"
    assert stats["spans_dropped"] == 1
    assert state["code"] == "INGEST_ORG_RATE_LIMIT"
    assert message in caplog.text


def test_a_line_refused_as_the_process_exits_is_reported(server, caplog):
    url, _, answer = server
    message = "Plan limit reached: 300 log and metric requests per minute."
    answer.update(
        status=429,
        body={"error": {"code": "INGEST_ORG_RATE_LIMIT", "message": message}},
    )
    transport = BatchTransport(url, "k", flush_interval=0.05)
    transport.track(_line(1))
    assert not transport.flush(0.3)  # still waiting to retry
    transport.shutdown()
    assert message in caplog.text
    assert transport.delivery_stats()["spans_dropped"] == 1


def test_a_custom_object_is_redacted_too(server):
    url, received, _ = server

    class Login:
        def __init__(self):
            self.password = "hunter2-hunter2"  # pragma: allowlist secret

    client = _Client(api_key="k", endpoint=url)  # pragma: allowlist secret
    client.log(level="INFO", message="signed in", attributes={"login": Login()})
    client._transport.shutdown()
    assert [r["path"] for r in received] == ["/api/v1/logs/ingest"]
    assert "hunter2" not in json.dumps(received)


FORKED_WORKER = """
import os, sys, time
from amund.transport import BatchTransport
transport = BatchTransport(sys.argv[1], "k", flush_interval=0.05)
while transport._client is None:  # macOS kills a fork made while this starts up
    time.sleep(0.01)
pid = os.fork()
if pid == 0:
    transport.track({"logs": [{"body": "from the worker"}]})
    os._exit(0 if transport.flush(5) else 1)
sys.exit(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]))
"""


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_a_forked_worker_still_sends(server):
    url, received, _ = server
    done = subprocess.run([sys.executable, "-c", FORKED_WORKER, url], timeout=30)
    assert done.returncode == 0
    assert [r["body"]["logs"][0]["body"] for r in received] == ["from the worker"]
