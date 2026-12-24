"""Run state helpers and the root marker (EVAL-SETTLE-03, -09, -15).

Every test reads the spans decoded from the OTLP request bodies (``wire``), so
it covers what the server is sent and not only what the SDK recorded.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
import time
from typing import Any

import pytest

import amund
from amund import tracing
from amund._internal import run_state

ROOT = "amund.run.root"
STATE = "amund.run.state"
REASON = "amund.run.state_reason"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    token = tracing._active_trace.set(None)
    monkeypatch.setattr(run_state, "_reason_warned", False)
    yield
    tracing._active_trace.reset(token)


def _wait_for_spans(wire: Any, count: int) -> None:
    deadline = time.monotonic() + 5
    while len(wire.spans) < count and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(wire.spans) >= count


# --- root marker -----------------------------------------------------------


@pytest.mark.req("EVAL-SETTLE-15")
def test_only_the_root_span_is_marked(wire):
    with amund.run("agent"), amund.span("inner", "agent"), amund.span("t", "tool"):
        pass
    wire.flush()
    assert wire.root().run == {ROOT: True}
    assert [s.run for s in wire.spans if not s.is_root] == [{}, {}]


@pytest.mark.req("EVAL-SETTLE-15")
def test_trace_agent_marks_its_root(wire):
    @amund.trace_agent("decorated")
    def work():
        amund.mark_done()

    work()
    wire.flush()
    assert wire.root().run == {ROOT: True, STATE: "done"}


@pytest.mark.req("EVAL-SETTLE-15")
def test_run_that_continues_a_remote_trace_is_not_marked(wire):
    remote = "00-" + "ab" * 16 + "-" + "cd" * 8 + "-01"
    with amund.run("downstream", incoming_traceparent=remote):
        amund.mark_ended_open()
    wire.flush()
    (span,) = wire.spans
    assert span.trace_id == "ab" * 16
    assert span.run == {STATE: "ended_open"}


@pytest.mark.req("EVAL-SETTLE-15")
def test_unusable_traceparent_starts_a_trace_of_our_own(wire):
    with amund.run("agent", incoming_traceparent="garbage"):
        pass
    wire.flush()
    assert wire.root().run == {ROOT: True}


@pytest.mark.req("EVAL-SETTLE-15")
def test_span_whose_parent_never_closed_is_not_a_second_root(wire):
    with amund.run("agent"):
        amund.span("never-closed").__enter__()
        with amund.span("child"):
            pass
    wire.flush()
    child = next(s for s in wire.spans if s.name == "child")
    assert child.parent_id == wire.root().span_id


@pytest.mark.req("EVAL-SETTLE-15")
def test_record_marks_its_root_in_json_metadata(monkeypatch):
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr("amund.client._send_trace", sent.append)
    client = amund.client._Client.__new__(amund.client._Client)
    client.record(agent="a", metadata={"k": "v"})
    assert sent[0]["spans"][0]["metadata"] == {"k": "v", ROOT: True}


# --- helpers ---------------------------------------------------------------


@pytest.mark.req("EVAL-SETTLE-03")
def test_waiting_is_sent_while_the_run_is_open(wire):
    with amund.run("agent"), amund.span("step"):
        amund.mark_waiting("human")
        _wait_for_spans(wire, 1)
        (waiting,) = list(wire.spans)
        assert waiting.run == {STATE: "waiting", REASON: "human"}
        assert waiting.start_ns == waiting.end_ns
        assert not waiting.is_root
    wire.flush()
    # The parent it named before the root existed is the root that arrived.
    assert waiting.parent_id == wire.root().span_id
    assert waiting.trace_id == wire.root().trace_id
    assert len(wire.spans) == 3


@pytest.mark.req("EVAL-SETTLE-03")
def test_waiting_carries_the_trace_fields(wire):
    """The server keeps thread, user and process from the first batch only."""
    with amund.run(
        "agent", thread_id="t-1", user_id="u-1", user_metadata={"plan": "pro"}
    ):
        amund.set_process_id("p-1")
        amund.link_record("order", "o-1")
        amund.set_prompt("greeting", 2)
        amund.set_outcome(success=True)
        amund.mark_waiting("human")
        _wait_for_spans(wire, 1)
        attrs = dict(wire.spans[0].attrs)
    assert attrs["amund.thread_id"] == "t-1"
    assert attrs["amund.user_id"] == "u-1"
    assert attrs["amund.user_metadata"] == '{"plan": "pro"}'
    assert attrs["amund.process_id"] == "p-1"
    # These belong to the root: the name, the outcome, records and prompts.
    left_out = ("amund.agent", "amund.framework", "amund.outcome", "amund.record_key")
    assert not [k for k in attrs if k.startswith((*left_out, "amund.prompt"))]


@pytest.mark.req("EVAL-SETTLE-03")
def test_run_that_finishes_after_waiting_reports_open(wire):
    """The server keeps the last state, so silence would hold a finished run."""
    with amund.run("agent"):
        amund.mark_waiting("external")
    wire.flush()
    assert [s.attrs.get(STATE) for s in wire.spans] == ["waiting", "open"]
    assert wire.root().run == {ROOT: True, STATE: "open"}


@pytest.mark.req("EVAL-SETTLE-03")
def test_repeated_waiting_is_sent_once(wire):
    with amund.run("agent"):
        for _ in range(5):
            amund.mark_waiting("scheduled")
    wire.flush()
    assert len(wire.spans) == 2


@pytest.mark.req("EVAL-SETTLE-03")
@pytest.mark.parametrize(
    ("mark", "expected"),
    [(amund.mark_done, "done"), (amund.mark_ended_open, "ended_open")],
)
def test_done_and_ended_open_ride_on_the_root(wire, mark, expected):
    with amund.run("agent"):
        amund.mark_waiting("human")
        with amund.span("step"):
            mark()
    wire.flush()
    assert wire.root().run == {ROOT: True, STATE: expected}


class _Hostile:
    def __str__(self) -> str:
        raise RuntimeError("customer code")

    __repr__ = __str__


@pytest.mark.req("EVAL-SETTLE-03")
@pytest.mark.parametrize("bad", ["lunch", "", None, 7, ["human"], _Hostile()])
def test_invalid_reason_is_dropped_and_warned_once(wire, caplog, bad):
    with caplog.at_level(logging.WARNING, logger="amund"), amund.run("agent"):
        amund.mark_waiting(bad)
        amund.mark_done()
        amund.mark_waiting(bad)
    wire.flush()
    assert wire.spans[0].run == {STATE: "waiting"}
    warnings = [r.getMessage() for r in caplog.records if "mark_waiting" in r.msg]
    assert len(warnings) == 1
    assert "lunch" not in warnings[0]


@pytest.mark.req("EVAL-SETTLE-03")
def test_reason_is_normalised_like_the_server_does(wire):
    with amund.run("agent"):
        amund.mark_waiting(" Human ")
    wire.flush()
    assert wire.spans[0].attrs[REASON] == "human"


@pytest.mark.req("EVAL-SETTLE-03")
def test_no_open_trace_is_a_no_op(wire, caplog):
    with amund.run("closed"):
        pass
    wire.flush()
    wire.spans.clear()
    with caplog.at_level(logging.DEBUG, logger="amund"):
        amund.mark_waiting("human")
        amund.mark_done()
        amund.mark_ended_open()
    wire.flush()
    assert wire.spans == []
    assert sum("no open trace" in r.getMessage() for r in caplog.records) == 3


@pytest.mark.req("EVAL-SETTLE-03")
def test_helpers_never_raise(wire, monkeypatch):
    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("exporter broke")

    monkeypatch.setattr("amund.otel_provider.emit_open_run_span", boom)
    with amund.run("agent"):
        amund.mark_waiting("human")


@pytest.mark.req("EVAL-SETTLE-03")
def test_failed_run_stays_failed(wire):
    with pytest.raises(ValueError), amund.run("agent"):
        amund.mark_waiting("human")
        raise ValueError("boom")
    wire.flush()
    assert wire.root().failed
    assert wire.root().attrs[STATE] == "open"


@pytest.mark.req("EVAL-SETTLE-03")
def test_unsampled_run_sends_no_waiting_span(wire):
    from amund.otel_provider import get_engine

    get_engine().resolve_sampled = lambda _trace_id: False  # type: ignore[method-assign]
    try:
        with amund.run("agent"):
            amund.mark_waiting("human")
        wire.flush()
    finally:
        del get_engine().resolve_sampled
    assert wire.spans == []


# --- isolation -------------------------------------------------------------


def _states_by_agent(wire: Any) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {}
    for root in wire.roots():
        spans = [s for s in wire.spans if s.trace_id == root.trace_id]
        out[root.name] = [s.attrs.get(STATE) for s in spans]
    return out


@pytest.mark.req("EVAL-SETTLE-03")
def test_two_async_runs_do_not_share_state(wire):
    async def one(name: str, mark: Any) -> None:
        with amund.run(name):
            await asyncio.sleep(0)
            mark()
            await asyncio.sleep(0.01)

    async def main() -> None:
        await asyncio.gather(
            one("a", lambda: amund.mark_waiting("human")),
            one("b", amund.mark_done),
            one("c", lambda: None),
        )

    asyncio.run(main())
    wire.flush()
    assert _states_by_agent(wire) == {
        "a": ["waiting", "open"],
        "b": ["done"],
        "c": [None],
    }


@pytest.mark.req("EVAL-SETTLE-03")
def test_two_threads_do_not_share_state(wire):
    barrier = threading.Barrier(2)

    def one(name: str, mark: Any) -> None:
        with amund.run(name):
            barrier.wait()
            mark()
            barrier.wait()

    threads = [
        threading.Thread(target=one, args=("a", amund.mark_ended_open)),
        threading.Thread(target=one, args=("b", amund.mark_done)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wire.flush()
    assert _states_by_agent(wire) == {"a": ["ended_open"], "b": ["done"]}


@pytest.mark.req("EVAL-SETTLE-03")
def test_run_closed_by_another_thread_mid_call_sends_nothing(wire, monkeypatch):
    """A ``waiting`` sent after the root would hold a run that has finished."""
    with amund.run("agent"):
        state = tracing.get_active_trace()
        amund.span("never-closed").__enter__()  # so the span stack is not empty
    # The worker read the state just before the run closed.
    monkeypatch.setattr(tracing, "get_active_trace", lambda: state)
    amund.mark_waiting("human")
    wire.flush()
    assert [s.run for s in wire.spans] == [{ROOT: True}]


@pytest.mark.req("EVAL-SETTLE-03")
def test_thread_with_a_copied_context_marks_the_same_run(wire):
    with amund.run("agent"):
        ctx = contextvars.copy_context()
        worker = threading.Thread(target=ctx.run, args=(amund.mark_done,))
        worker.start()
        worker.join()
    wire.flush()
    assert wire.root().attrs[STATE] == "done"


# --- legacy JSON transport ---------------------------------------------------


@pytest.mark.req("EVAL-SETTLE-15")
def test_legacy_json_transport_carries_the_same_facts(monkeypatch):
    sent: list[dict[str, Any]] = []

    class _Transport:
        def track(self, event: dict[str, Any]) -> bool:
            sent.extend(event["traces"])
            return True

    monkeypatch.setenv("AMUND_LEGACY_TRANSPORT", "1")
    monkeypatch.setattr(tracing, "_transport", _Transport())
    with amund.run("agent") as r:
        amund.mark_waiting("human")
        assert len(sent) == 1
    waiting, final = sent
    (marker,) = waiting["spans"]
    root = final["spans"][0]
    assert waiting["trace"]["trace_id"] == r.trace_id
    assert marker["parent_span_id"] == root["span_id"]
    assert marker["metadata"] == {STATE: "waiting", REASON: "human"}
    assert root["metadata"] == {ROOT: True, STATE: "open"}
    assert all("run_attributes" not in s for e in sent for s in e["spans"])
