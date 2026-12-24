"""OpenAI Agents runs that stop for tool approval end ``ended_open``.

EVAL-SETTLE-09. The real ``Runner`` with a scripted model; ``interruptions`` is
read from the result the patched ``Runner.run*`` returns.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("agents", reason="openai-agents not installed")

import agents  # noqa: E402
from openai.types.responses import (  # noqa: E402
    Response,
    ResponseCompletedEvent,
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
)

import amund  # noqa: E402
from amund import tracing  # noqa: E402
from amund.adapters import openai_agents as adapter  # noqa: E402

STATE = "amund.run.state"


class _Model(agents.Model):
    """Calls ``tool`` once, then answers."""

    def __init__(self, tool: str) -> None:
        self._tool = tool

    def _output(self, model_input: Any) -> list[Any]:
        answered = isinstance(model_input, list) and any(
            isinstance(i, dict) and i.get("type") == "function_call_output"
            for i in model_input
        )
        if answered:
            text = ResponseOutputText(text="ok", type="output_text", annotations=[])
            return [
                ResponseOutputMessage(
                    id="m",
                    content=[text],
                    role="assistant",
                    status="completed",
                    type="message",
                )
            ]
        arguments = '{"input": "go"}' if self._tool == "inner" else "{}"
        return [
            ResponseFunctionToolCall(
                call_id=f"call-{self._tool}",
                name=self._tool,
                arguments=arguments,
                type="function_call",
            )
        ]

    async def get_response(self, system_instructions, input, *a, **k):  # noqa: ANN001, A002
        return agents.ModelResponse(
            output=self._output(input), usage=agents.Usage(), response_id=None
        )

    async def stream_response(self, system_instructions, input, *a, **k):  # noqa: ANN001, A002
        yield ResponseCompletedEvent(
            type="response.completed",
            sequence_number=0,
            response=Response(
                id="r",
                created_at=0,
                model="fake",
                object="response",
                output=self._output(input),
                tool_choice="none",
                tools=[],
                parallel_tool_calls=False,
            ),
        )


def _agent(name: str = "support", *, approval: bool = True) -> Any:
    @agents.function_tool(name_override="refund", needs_approval=approval)
    def refund() -> str:
        """Refund it."""
        return "refunded"

    return agents.Agent(name=name, model=_Model("refund"), tools=[refund])


@pytest.fixture(autouse=True)
def _installed():
    agents.set_tracing_disabled(True)
    token = tracing._active_trace.set(None)
    adapter.uninstall()
    assert adapter.install()
    yield
    adapter.uninstall()
    tracing._active_trace.reset(token)


def _approved(result: Any) -> Any:
    state = result.to_state()
    for item in result.interruptions:
        state.approve(item)
    return state


@pytest.mark.req("EVAL-SETTLE-09")
def test_approval_ends_the_run_open_and_the_resume_completes_normally(wire):
    async def main() -> None:
        agent = _agent()
        paused = await agents.Runner.run(agent, "refund me")
        assert paused.interruptions
        wire.flush()
        assert wire.root().attrs[STATE] == "ended_open"
        assert not any(s.failed for s in wire.spans)
        wire.spans.clear()

        finished = await agents.Runner.run(agent, _approved(paused))
        assert finished.final_output == "ok"
        wire.flush()
        assert wire.root().run == {"amund.run.root": True}

    asyncio.run(main())


@pytest.mark.req("EVAL-SETTLE-09")
def test_run_sync(wire):
    assert agents.Runner.run_sync(_agent(), "refund me").interruptions
    wire.flush()
    assert wire.root().attrs[STATE] == "ended_open"


@pytest.mark.req("EVAL-SETTLE-09")
def test_run_streamed(wire):
    async def main() -> None:
        result = agents.Runner.run_streamed(_agent(), "refund me")
        async for _ in result.stream_events():
            pass
        assert result.interruptions

    asyncio.run(main())
    wire.flush()
    assert wire.root().attrs[STATE] == "ended_open"


@pytest.mark.req("EVAL-SETTLE-09")
def test_run_without_approval_sends_no_state(wire):
    agents.Runner.run_sync(_agent(approval=False), "refund me")
    wire.flush()
    assert wire.root().run == {"amund.run.root": True}


@pytest.mark.req("EVAL-SETTLE-09")
@pytest.mark.parametrize("nested", [False, True])
def test_approved_inside_the_same_run_is_not_left_open(wire, nested):
    agent = _agent()
    if nested:
        tool = agent.as_tool(tool_name="inner", tool_description="d")
        agent = agents.Agent(name="outer", model=_Model("inner"), tools=[tool])

    async def main(approve: bool) -> None:
        with amund.run("app"):
            result = await agents.Runner.run(agent, "refund me")
            assert result.interruptions
            if approve:
                result = await agents.Runner.run(agent, _approved(result))
                assert not result.interruptions

    asyncio.run(main(approve=False))
    wire.flush()
    assert wire.root().attrs[STATE] == "ended_open"
    wire.spans.clear()

    asyncio.run(main(approve=True))
    wire.flush()
    assert STATE not in wire.root().attrs


@pytest.mark.req("EVAL-SETTLE-09")
def test_state_set_by_the_app_wins(wire):
    with amund.run("app"):
        agents.Runner.run_sync(_agent(), "refund me")
        amund.mark_done()
    wire.flush()
    assert wire.root().attrs[STATE] == "done"
