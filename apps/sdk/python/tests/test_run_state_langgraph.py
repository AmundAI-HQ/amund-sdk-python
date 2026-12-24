"""LangGraph interrupts end the run ``ended_open`` (EVAL-SETTLE-09).

Real graphs, read back from the OTLP request bodies. LangGraph 1.x returns
``__interrupt__`` to the caller instead of raising, and does not put it in the
callback output, so these also pin where the adapter can see an interrupt.
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any, TypedDict

import pytest

pytest.importorskip("langgraph")
pytest.importorskip("langchain_core")

from langchain_core.runnables import RunnableLambda  # noqa: E402
from langgraph.checkpoint.memory import MemorySaver  # noqa: E402
from langgraph.graph import END, START, StateGraph  # noqa: E402
from langgraph.types import Command, interrupt  # noqa: E402

import amund  # noqa: E402
from amund import tracing  # noqa: E402
from amund.adapters import langgraph as lga  # noqa: E402

STATE = "amund.run.state"


class _S(TypedDict, total=False):
    x: str


def _ask(_s: _S) -> _S:
    return {"x": str(interrupt("ok?"))}


async def _aask(_s: _S) -> _S:
    return {"x": str(interrupt("ok?"))}


def _graph(node: Any, *, checkpoint: bool = True) -> Any:
    g = StateGraph(_S)
    g.add_node("n", node)
    g.add_edge(START, "n")
    g.add_edge("n", END)
    return g.compile(checkpointer=MemorySaver() if checkpoint else None)


def _cfg(thread: str = "1") -> dict[str, Any]:
    return {"configurable": {"thread_id": thread}}


@pytest.fixture(autouse=True)
def _installed():
    token = tracing._active_trace.set(None)
    lga.uninstall()
    lga.install()
    yield
    lga.uninstall()
    tracing._active_trace.reset(token)


@pytest.mark.req("EVAL-SETTLE-09")
def test_interrupt_ends_the_run_open_and_the_resume_completes_normally(wire):
    graph = _graph(_ask)
    out = graph.invoke({"x": ""}, _cfg())
    assert out["__interrupt__"]
    wire.flush()
    assert wire.root().attrs[STATE] == "ended_open"
    assert not any(s.failed for s in wire.spans)
    assert [s.attrs.get(STATE) for s in wire.spans].count("ended_open") == 1

    wire.spans.clear()
    assert graph.invoke(Command(resume="yes"), _cfg()) == {"x": "yes"}
    wire.flush()
    assert wire.root().run == {"amund.run.root": True}


@pytest.mark.req("EVAL-SETTLE-09")
@pytest.mark.parametrize("mode", ["values", "updates"])
def test_streamed_interrupt(wire, mode):
    chunks = list(_graph(_ask).stream({"x": ""}, _cfg(), stream_mode=mode))
    assert "__interrupt__" in chunks[-1]
    wire.flush()
    assert wire.root().attrs[STATE] == "ended_open"


@pytest.mark.req("EVAL-SETTLE-09")
@pytest.mark.skipif(sys.version_info < (3, 11), reason="interrupt() needs 3.11 async")
def test_async_interrupt(wire):
    asyncio.run(_graph(_aask).ainvoke({"x": ""}, _cfg()))
    wire.flush()
    assert wire.root().attrs[STATE] == "ended_open"


@pytest.mark.req("EVAL-SETTLE-09")
@pytest.mark.parametrize("how", ["as_node", "called_in_node", "own_checkpointer"])
def test_interrupt_in_a_nested_graph_marks_the_outer_root(wire, how):
    if how == "own_checkpointer":
        # Pauses on its own thread; the outer graph carries on to its end.
        inner = _graph(_ask)

        def node(_s: _S) -> _S:
            inner.invoke({"x": ""}, _cfg("inner"))
            return {"x": "sent for approval"}
    else:
        sub = _graph(_ask, checkpoint=False)
        node = sub if how == "as_node" else lambda s: sub.invoke(s)
    with amund.run("outer"):
        _graph(node).invoke({"x": ""}, _cfg())
    wire.flush()
    assert wire.root().name == "outer"
    assert wire.root().attrs[STATE] == "ended_open"


@pytest.mark.req("EVAL-SETTLE-09")
def test_graph_inside_a_plain_chain(wire):
    graph = _graph(_ask)
    RunnableLambda(lambda s: graph.invoke(s, _cfg())).invoke({"x": ""})
    wire.flush()
    assert wire.root().attrs[STATE] == "ended_open"


@pytest.mark.req("EVAL-SETTLE-09")
def test_parent_command_is_a_handoff_not_an_interrupt(wire):
    sub = _graph(
        lambda _s: Command(goto="m", graph=Command.PARENT, update={"x": "p"}),
        checkpoint=False,
    )
    g = StateGraph(_S)
    g.add_node("n", sub)
    g.add_node("m", lambda _s: {"x": "m"})
    g.add_edge(START, "n")
    g.add_edge("m", END)
    graph = g.compile(checkpointer=MemorySaver())
    assert graph.invoke({"x": ""}, _cfg()) == {"x": "m"}
    wire.flush()
    assert wire.root().run == {"amund.run.root": True}


@pytest.mark.req("EVAL-SETTLE-09")
def test_only_interrupts_are_interrupts():
    from langgraph import errors

    assert lga._is_interrupt(errors.GraphInterrupt())
    assert not lga._is_interrupt(errors.GraphBubbleUp())
    assert not lga._is_interrupt(errors.ParentCommand(Command()))
    assert not lga._is_interrupt(ValueError())
    assert not lga._is_interrupt(None)


@pytest.mark.req("EVAL-SETTLE-09")
def test_resumed_inside_the_same_run_is_not_left_open(wire):
    graph = _graph(_ask)
    with amund.run("outer"):
        graph.invoke({"x": ""}, _cfg())
        graph.invoke(Command(resume="yes"), _cfg())
    wire.flush()
    assert STATE not in wire.root().attrs


@pytest.mark.req("EVAL-SETTLE-09")
def test_another_thread_finishing_does_not_close_the_pause(wire):
    with amund.run("outer"):
        _graph(_ask).invoke({"x": ""}, _cfg("a"))
        _graph(lambda _s: {"x": "1"}).invoke({"x": ""}, _cfg("b"))
    wire.flush()
    assert wire.root().attrs[STATE] == "ended_open"


@pytest.mark.req("EVAL-SETTLE-09")
def test_state_set_by_the_app_wins(wire):
    with amund.run("outer"):
        amund.mark_done()
        _graph(_ask).invoke({"x": ""}, _cfg())
    wire.flush()
    assert wire.root().attrs[STATE] == "done"


@pytest.mark.req("EVAL-SETTLE-09")
def test_waiting_set_by_the_app_survives_an_interrupt(wire):
    def node(_s: _S) -> _S:
        amund.mark_waiting("human")
        return _ask(_s)

    _graph(node).invoke({"x": ""}, _cfg())
    wire.flush()
    assert wire.root().run == {
        "amund.run.root": True,
        STATE: "waiting",
        "amund.run.state_reason": "human",
    }


@pytest.mark.req("EVAL-SETTLE-09")
def test_failure_after_an_interrupt_stays_a_failure(wire):
    with pytest.raises(ValueError), amund.run("outer"):
        _graph(_ask).invoke({"x": ""}, _cfg())
        raise ValueError("boom")
    wire.flush()
    assert wire.root().failed
    assert STATE not in wire.root().attrs


@pytest.mark.req("EVAL-SETTLE-09")
def test_concurrent_graphs_are_isolated(wire):
    async def main() -> None:
        await asyncio.gather(
            _graph(_aask).ainvoke({"x": ""}, _cfg("a")),
            _graph(lambda _s: {"x": "1"}).ainvoke({"x": ""}, _cfg("b")),
        )

    asyncio.run(main())
    wire.flush()
    assert sorted(str(s.attrs.get(STATE)) for s in wire.roots()) == [
        "None",
        "ended_open",
    ]
