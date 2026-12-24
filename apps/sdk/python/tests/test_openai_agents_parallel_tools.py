"""Parallel and sequential tool-call recording tests for the OpenAI Agents adapter.

Adapter: `apps/sdk/python/src/amund/adapters/openai_agents.py`

Uses the real `agents.Runner` with a fake `Model` (in-process, no network) so
the tests prove the SDK's real `on_tool_start` / `on_tool_end` hooks overlap
for concurrent tool calls.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest

pytest.importorskip("agents", reason="openai-agents not installed")

from agents import (  # noqa: E402
    Agent,
    Model,
    ModelResponse,
    Runner,
    Usage,
    function_tool,
    set_tracing_disabled,
)
from openai.types.responses import (  # noqa: E402
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
)

import amund  # noqa: E402
from amund import tracing  # noqa: E402
from amund.adapters import openai_agents as adapter  # noqa: E402
from amund.spans import SpanData, SpanType  # noqa: E402
from amund.tracing import _active_trace, _TraceState  # noqa: E402

set_tracing_disabled(True)


@pytest.fixture(autouse=True)
def _installed():
    amund._reset_for_testing()
    adapter.uninstall()
    adapter.install()
    yield
    _active_trace.set(None)
    amund._reset_for_testing()
    adapter.uninstall()


def _text(text: str) -> ResponseOutputMessage:
    return ResponseOutputMessage(
        id="m1",
        type="message",
        role="assistant",
        status="completed",
        content=[ResponseOutputText(type="output_text", text=text, annotations=[])],
    )


def _call(name: str, args: str, call_id: str) -> ResponseFunctionToolCall:
    return ResponseFunctionToolCall(
        type="function_call",
        call_id=call_id,
        name=name,
        arguments=args,
        id=f"fc_{call_id}",
    )


def _usage() -> Usage:
    return Usage(requests=1, input_tokens=20, output_tokens=10, total_tokens=30)


class _MultiOutputScriptedModel(Model):
    """Fake Model whose each turn returns a list of output items."""

    def __init__(self, turns: list[list[object]]):
        self._turns = [list(t) for t in turns]

    async def get_response(self, *a, **k):
        return ModelResponse(
            output=self._turns.pop(0), usage=_usage(), response_id=None
        )

    def stream_response(self, *a, **k):
        raise NotImplementedError


def _last_tool_spans() -> tuple[dict, list[dict]]:
    trace = tracing._get_last_trace()
    assert trace is not None
    tools = [s for s in trace["spans"] if s["type"] == "tool"]
    return trace, tools


def test_two_overlapping_calls_to_same_tool_reverse_order():
    """Two parallel calls to one tool finishing in reverse order emit two spans."""
    slow_started = asyncio.Event()
    fast_started = asyncio.Event()
    fast_done = asyncio.Event()

    @function_tool
    async def lookup(item: str) -> str:
        """Look up an item."""
        if item == "slow":
            slow_started.set()
            await fast_started.wait()
            await fast_done.wait()
            await asyncio.sleep(0.06)
            return "result:slow"
        fast_started.set()
        await slow_started.wait()
        await asyncio.sleep(0.02)
        fast_done.set()
        return "result:fast"

    model = _MultiOutputScriptedModel(
        [
            [
                _call("lookup", '{"item": "slow"}', "call_slow"),
                _call("lookup", '{"item": "fast"}', "call_fast"),
            ],
            [_text("both done")],
        ]
    )
    agent = Agent(name="parallel-same", model=model, tools=[lookup])

    asyncio.run(Runner.run(agent, "run both"))

    trace, tools = _last_tool_spans()
    assert trace["trace"]["status"] == "completed"
    assert len(tools) == 2

    by_item = {s["input_data"]["item"]: s for s in tools}
    assert set(by_item.keys()) == {"slow", "fast"}

    fast_span = by_item["fast"]
    slow_span = by_item["slow"]

    assert fast_span["name"] == "lookup"
    assert fast_span["output_data"] == {"text": "result:fast"}
    assert fast_span["status"] == "completed"
    assert fast_span["duration_ms"] > 0

    assert slow_span["name"] == "lookup"
    assert slow_span["output_data"] == {"text": "result:slow"}
    assert slow_span["status"] == "completed"
    assert slow_span["duration_ms"] > fast_span["duration_ms"]


def test_three_parallel_calls_to_same_tool_one_failing():
    """Three parallel calls to one tool where one raises record all three accurately."""
    entered = 0
    all_entered = asyncio.Event()
    b_done = asyncio.Event()
    boom_done = asyncio.Event()

    @function_tool
    async def fetch(key: str) -> str:
        """Fetch a record."""
        nonlocal entered
        entered += 1
        if entered == 3:
            all_entered.set()
        await all_entered.wait()

        if key == "ok_b":
            await asyncio.sleep(0.01)
            b_done.set()
            return "val:ok_b"
        if key == "boom":
            await b_done.wait()
            await asyncio.sleep(0.02)
            boom_done.set()
            raise ValueError("bad key")
        await boom_done.wait()
        await asyncio.sleep(0.02)
        return "val:ok_a"

    model = _MultiOutputScriptedModel(
        [
            [
                _call("fetch", '{"key": "ok_a"}', "call_a"),
                _call("fetch", '{"key": "boom"}', "call_boom"),
                _call("fetch", '{"key": "ok_b"}', "call_b"),
            ],
            [_text("handled")],
        ]
    )
    agent = Agent(name="parallel-three", model=model, tools=[fetch])

    asyncio.run(Runner.run(agent, "run three"))

    trace, tools = _last_tool_spans()
    assert trace["trace"]["status"] == "completed"
    assert len(tools) == 3

    by_key = {s["input_data"]["key"]: s for s in tools}
    assert set(by_key.keys()) == {"ok_a", "boom", "ok_b"}

    assert by_key["ok_a"]["status"] == "completed"
    assert by_key["ok_a"]["output_data"] == {"text": "val:ok_a"}
    assert by_key["ok_a"]["duration_ms"] > 0

    assert by_key["ok_b"]["status"] == "completed"
    assert by_key["ok_b"]["output_data"] == {"text": "val:ok_b"}
    assert by_key["ok_b"]["duration_ms"] > 0

    assert by_key["boom"]["status"] == "failed"
    assert "bad key" in (by_key["boom"].get("error_message") or "")
    assert by_key["boom"].get("exception_type") == "ValueError"
    assert by_key["boom"]["duration_ms"] > 0


def test_two_different_tools_in_parallel():
    """Two distinct tools overlapping in parallel record both spans accurately."""
    alpha_started = asyncio.Event()
    beta_started = asyncio.Event()
    beta_done = asyncio.Event()

    @function_tool
    async def alpha(x: int) -> str:
        """Alpha tool."""
        alpha_started.set()
        await beta_started.wait()
        await beta_done.wait()
        await asyncio.sleep(0.02)
        return f"alpha:{x}"

    @function_tool
    async def beta(y: int) -> str:
        """Beta tool."""
        beta_started.set()
        await alpha_started.wait()
        await asyncio.sleep(0.01)
        beta_done.set()
        return f"beta:{y}"

    model = _MultiOutputScriptedModel(
        [
            [
                _call("alpha", '{"x": 1}', "call_alpha"),
                _call("beta", '{"y": 2}', "call_beta"),
            ],
            [_text("done")],
        ]
    )
    agent = Agent(name="parallel-diff", model=model, tools=[alpha, beta])

    asyncio.run(Runner.run(agent, "both tools"))

    trace, tools = _last_tool_spans()
    assert trace["trace"]["status"] == "completed"
    assert len(tools) == 2

    by_name = {s["name"]: s for s in tools}
    assert set(by_name.keys()) == {"alpha", "beta"}
    assert by_name["alpha"]["input_data"] == {"x": 1}
    assert by_name["alpha"]["output_data"] == {"text": "alpha:1"}
    assert by_name["alpha"]["status"] == "completed"
    assert by_name["alpha"]["duration_ms"] > 0

    assert by_name["beta"]["input_data"] == {"y": 2}
    assert by_name["beta"]["output_data"] == {"text": "beta:2"}
    assert by_name["beta"]["status"] == "completed"
    assert by_name["beta"]["duration_ms"] > 0


def test_same_tool_twice_sequentially():
    """Calling the same tool twice in separate turns records both spans accurately."""

    @function_tool
    async def lookup(item: str) -> str:
        """Look up an item."""
        return f"seq:{item}"

    model = _MultiOutputScriptedModel(
        [
            [_call("lookup", '{"item": "first"}', "call_1")],
            [_call("lookup", '{"item": "second"}', "call_2")],
            [_text("all done")],
        ]
    )
    agent = Agent(name="sequential-same", model=model, tools=[lookup])

    asyncio.run(Runner.run(agent, "one then two"))

    trace, tools = _last_tool_spans()
    assert trace["trace"]["status"] == "completed"
    assert len(tools) == 2

    assert tools[0]["name"] == "lookup"
    assert tools[0]["input_data"] == {"item": "first"}
    assert tools[0]["output_data"] == {"text": "seq:first"}
    assert tools[0]["status"] == "completed"
    assert tools[0]["duration_ms"] >= 0

    assert tools[1]["name"] == "lookup"
    assert tools[1]["input_data"] == {"item": "second"}
    assert tools[1]["output_data"] == {"text": "seq:second"}
    assert tools[1]["status"] == "completed"
    assert tools[1]["duration_ms"] >= 0


def _make_hooks():
    state = _TraceState(trace_id=uuid.uuid4().hex, agent_name="fallback-agent")
    root = SpanData(trace_id=state.trace_id, type=SpanType.AGENT, name="fallback-agent")
    state.span_stack.append(root)
    _active_trace.set(state)
    hooks = adapter._build_av_run_hooks()(
        state, root, {"name": "fallback-agent"}, user_hooks=None
    )
    return state, hooks


def test_fallback_without_tool_call_id_refuses_to_guess_on_overlap_then_recovers():
    """Without tool_call_id, overlapping same-tool calls drop rather than mismatch."""
    state, hooks = _make_hooks()
    agent = SimpleNamespace(name="fallback-agent")
    tool = SimpleNamespace(name="shell")
    ctx_a = SimpleNamespace(tool_arguments='{"cmd": "a"}')
    ctx_b = SimpleNamespace(tool_arguments='{"cmd": "b"}')
    ctx_c = SimpleNamespace(tool_arguments='{"cmd": "c"}')

    async def _run():
        # Two overlapping calls without tool_call_id -> cannot match safely.
        await hooks.on_tool_start(ctx_a, agent, tool)
        await hooks.on_tool_start(ctx_b, agent, tool)
        await hooks.on_tool_end(ctx_b, agent, tool, "out_b")
        await hooks.on_tool_end(ctx_a, agent, tool, "out_a")

        # Once the ambiguous overlap clears, a sequential call works normally.
        await hooks.on_tool_start(ctx_c, agent, tool)
        await hooks.on_tool_end(ctx_c, agent, tool, "out_c")

    asyncio.run(_run())

    tools = [s for s in state.completed_spans if s.type == SpanType.TOOL]
    assert len(tools) == 1
    assert tools[0].name == "shell"
    assert tools[0].input_data == {"cmd": "c"}
    assert tools[0].output_data == {"text": "out_c"}
    assert tools[0].status == "completed"


def test_fallback_without_tool_call_id_records_different_tools_in_parallel():
    """Without tool_call_id, two different overlapping tool objects still match."""
    state, hooks = _make_hooks()
    agent = SimpleNamespace(name="fallback-agent")
    tool_a = SimpleNamespace(name="tool_a")
    tool_b = SimpleNamespace(name="tool_b")
    shared_ctx = SimpleNamespace()

    async def _run():
        await hooks.on_tool_start(shared_ctx, agent, tool_a)
        await hooks.on_tool_start(shared_ctx, agent, tool_b)
        await hooks.on_tool_end(shared_ctx, agent, tool_b, "res_b")
        await hooks.on_tool_end(shared_ctx, agent, tool_a, "res_a")

    asyncio.run(_run())

    tools = [s for s in state.completed_spans if s.type == SpanType.TOOL]
    assert len(tools) == 2
    by_name = {s.name: s for s in tools}
    assert by_name["tool_a"].output_data == {"text": "res_a"}
    assert by_name["tool_b"].output_data == {"text": "res_b"}
