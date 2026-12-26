"""A sign-in page or proxy before the API must not look like success (amund-agile#661).

Runs against real local servers: one answers with a redirect to a second host, the
other is that host's sign-in page.
"""

from __future__ import annotations

import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import amund
from amund._internal import diagnostics
from amund.prompts import PromptError

KEY = "mhq_" + "a" * 40


@pytest.fixture
def servers():
    """Yield (redirecting url by status, sign-in page url, requests the page saw)."""
    seen: list[tuple[str, str]] = []
    started: list[ThreadingHTTPServer] = []

    def serve(status: int, headers: dict[str, str], body: bytes, log: bool) -> str:
        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if log:
                    seen.append((self.command, self.path))
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _answer

            def log_message(self, *_args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        started.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return f"127.0.0.1:{server.server_port}"

    page = serve(200, {"Content-Type": "text/html; charset=UTF-8"}, b"<html>", True)
    login = f"http://localhost:{page.split(':')[1]}/login?token=hush"

    def redirect(status: int) -> str:
        return f"http://{serve(status, {'Location': login}, b'', False)}"

    yield redirect, f"http://{page}", seen
    for server in started:
        server.shutdown()
        server.server_close()


@pytest.fixture(autouse=True)
def _reset():
    diagnostics._reset_for_testing()
    yield
    amund.shutdown()
    diagnostics._reset_for_testing()


@pytest.fixture(params=[302, 307, 200])
def answer(request, servers):
    """(status, base url, requests the sign-in page saw)."""
    redirect, page, seen = servers
    url = page if request.param == 200 else redirect(request.param)
    return request.param, url, seen


def _names_the_cause(text: str, status: int) -> None:
    assert f"HTTP {status}" in text
    assert "sign-in page or proxy" in text
    assert "hush" not in text


def test_outcome_by_key_returns_none_and_logs_the_cause_once(answer, caplog):
    status, url, seen = answer
    with caplog.at_level(logging.WARNING, logger="amund"):
        result = amund.record_outcome_by_key(
            key_type="ticket",
            key_value="1",
            success=True,
            api_key=KEY,
            endpoint=f"{url}/api/v1/traces/batch",
        )
    assert result is None
    lines = [r.getMessage() for r in caplog.records if "outcome" in r.getMessage()]
    assert len(lines) == 1
    _names_the_cause(lines[0], status)
    assert "This request was not saved" in lines[0]
    assert len(seen) == (1 if status == 200 else 0)


def test_get_prompt_raises_the_cause(answer):
    status, url, _seen = answer
    amund.init(api_key=KEY, endpoint=f"{url}/api/v1/traces/batch")
    with pytest.raises(PromptError) as excinfo:
        amund.get_prompt("triage")
    _names_the_cause(str(excinfo.value), status)


def test_traces_and_logs_are_dropped_not_sent(answer, caplog):
    status, url, seen = answer
    amund.init(api_key=KEY, endpoint=f"{url}/api/v1/traces/batch")
    with caplog.at_level(logging.WARNING, logger="amund"):
        with amund.run("bot"):
            amund.log("info", "hello")
        amund.flush()
    stats = amund.delivery_stats()
    assert stats["spans_sent"] == 0
    assert stats["spans_dropped"] >= 2  # the run's span and the log line
    _names_the_cause(stats["last_export_error"], status)
    drops = [r.getMessage() for r in caplog.records if "dropped" in r.getMessage()]
    assert any("span(s)" in d for d in drops)
    assert any("log(s)" in d for d in drops)
    if status != 200:
        assert seen == [], "a redirect was followed to another host"
