"""Run totals of a claude-agent-sdk run come from its ``ResultMessage``.

An ``AssistantMessage`` carries the usage known when its content block finished, so
``output_tokens`` is a partial count (often 1). The true totals are only on the result:
``model_usage`` (every model call, cumulative), ``usage`` (main loop, this turn) and
``total_cost_usd``. Field names follow claude-agent-sdk 0.2.200, which passes the CLI's
``modelUsage`` through unchanged (camelCase keys). Mocks are matched by ``__name__``.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from amund import tracing
from amund.adapters import claude_agent_sdk as adapter

HAIKU = "claude-haiku-4-5-20251001"
SONNET = "claude-sonnet-4-5-20250929"


class TextBlock:
    def __init__(self, text):
        self.text = text


class ThinkingBlock:
    def __init__(self, thinking="internal"):
        self.thinking = thinking


class ToolUseBlock:
    def __init__(self, name, inp=None, id=None):
        self.id = id
        self.name = name
        self.input = inp


class AssistantMessage:
    def __init__(self, message_id, usage, block=None, model=HAIKU, parent=None):
        self.message_id = message_id
        self.usage = usage
        self.content = [block or TextBlock(message_id or "text")]
        self.model = model
        self.parent_tool_use_id = parent


class UserMessage:
    content = "ok"


class ResultMessage:
    def __init__(self, cost=None, usage=None, model_usage=None, is_error=False):
        self.is_error = is_error
        self.total_cost_usd = cost
        self.usage = usage
        self.model_usage = model_usage


def _usage(inp=0, out=0, read=0, write=0):
    return {
        "input_tokens": inp,
        "output_tokens": out,
        "cache_read_input_tokens": read,
        "cache_creation_input_tokens": write,
    }


def _model(cost, inp=0, out=0, read=0, write=0):
    return {
        "inputTokens": inp,
        "outputTokens": out,
        "cacheReadInputTokens": read,
        "cacheCreationInputTokens": write,
        "webSearchRequests": 0,
        "costUSD": cost,
        "contextWindow": 200000,
        "maxOutputTokens": 32000,
    }


def _llm():
    trace = tracing._get_last_trace()
    assert trace is not None
    return [s for s in trace["spans"] if s.get("type") == "llm"]


def _run(*messages, error=None):
    async def upstream(*args, **kwargs):
        for msg in messages:
            yield msg
        if error:
            raise error

    async def go():
        return [m async for m in adapter._wrap_module_query(upstream)(prompt="hi")]

    assert asyncio.run(go()) == list(messages)
    return _llm()


def _sum(spans, key):
    return sum(s.get(key) or 0 for s in spans)


def test_uses_the_results_output_tokens_and_cost():
    spans = _run(
        AssistantMessage("m1", _usage(1000, 1)),
        ResultMessage(
            0.0035, _usage(1000, 500), {HAIKU: _model(0.0035, inp=1000, out=500)}
        ),
    )
    assert len(spans) == 1
    assert spans[0]["input_tokens"] == 1000
    assert spans[0]["output_tokens"] == 500
    assert spans[0]["total_tokens"] == 1500
    assert spans[0]["cost_usd"] == pytest.approx(0.0035)


def test_a_response_split_over_messages_is_one_step():
    spans = _run(
        AssistantMessage("m1", _usage(1000, 1), ThinkingBlock()),
        AssistantMessage("m1", _usage(1000, 1), TextBlock("Let me look.")),
        # A parallel sub-agent's message lands between two blocks of m1.
        AssistantMessage("s1", _usage(50, 1), parent="toolu_1"),
        AssistantMessage("m1", _usage(1000, 1), ToolUseBlock("Read", {"p": 1}, "t1")),
        error=None,
    )
    assert [s["input_tokens"] for s in spans] == [1000, 50]
    content = spans[0]["output_data"]["content"]
    assert "Let me look." in content
    assert "[tool:Read]" in content


def test_messages_without_an_id_keep_the_old_rule():
    spans = _run(
        AssistantMessage(None, _usage(10, 5), ThinkingBlock()),
        AssistantMessage(None, _usage(10, 5)),
        UserMessage(),
        AssistantMessage(None, _usage(20, 5)),
    )
    assert [s["input_tokens"] for s in spans] == [10, 20]


def test_cache_tokens_are_priced_once():
    # haiku 4.5 per million: input 1.00, cache read 0.10, cache write 1.25, output 5.00.
    spans = _run(
        AssistantMessage("m1", _usage(1000, 100, read=5000, write=2000)),
        error=None,
    )
    assert spans[0]["input_tokens"] == 8000
    assert spans[0]["cost_usd"] == pytest.approx(
        (1000 * 1.00 + 5000 * 0.10 + 2000 * 1.25 + 100 * 5.00) / 1e6
    )


def test_totals_match_over_several_turns_with_cache():
    # 1h cache writes cost more than the pricing table's rate; Claude's cost wins.
    spans = _run(
        AssistantMessage("m1", _usage(10, 1, write=5000)),
        UserMessage(),
        AssistantMessage("m2", _usage(20, 1, read=5000)),
        ResultMessage(
            0.0125,
            _usage(30, 400, 5000, 5000),
            {HAIKU: _model(0.0125, 30, 400, 5000, 5000)},
        ),
    )
    assert [s["input_tokens"] for s in spans] == [5010, 5020]
    assert _sum(spans, "output_tokens") == 400
    assert _sum(spans, "cost_usd") == pytest.approx(0.0125)
    assert spans[0]["cache_write_tokens"] == 5000
    assert spans[1]["cached_input_tokens"] == 5000


def test_models_subagents_and_unseen_calls_stay_apart():
    spans = _run(
        AssistantMessage("m1", _usage(100, 1), model=SONNET),
        AssistantMessage("s1", _usage(50, 1), model=SONNET, parent="toolu_1"),
        AssistantMessage("m2", _usage(200, 1), model=SONNET),
        ResultMessage(
            0.02,
            _usage(300, 70),
            {
                f"{SONNET}[1m]": _model(0.015, inp=350, out=100),
                HAIKU: _model(0.005, inp=900, out=30),  # e.g. compaction
            },
        ),
    )
    sonnet = [s for s in spans if s["model"] == SONNET]
    haiku = [s for s in spans if s["model"] == HAIKU]
    assert len(sonnet) == 3
    assert _sum(sonnet, "output_tokens") == 100
    assert _sum(sonnet, "cost_usd") == pytest.approx(0.015)
    assert [(s["input_tokens"], s["output_tokens"]) for s in haiku] == [(900, 30)]
    assert haiku[0]["metadata"]["usage_source"] == "result_message"
    assert _sum(spans, "cost_usd") == pytest.approx(0.02)


def test_cumulative_results_are_not_added_together():
    spans = _run(
        AssistantMessage("m1", _usage(100, 1)),
        ResultMessage(0.001, _usage(100, 50), {HAIKU: _model(0.001, 100, 50)}),
        AssistantMessage("m2", _usage(200, 1)),
        ResultMessage(0.003, _usage(200, 60), {HAIKU: _model(0.003, 300, 110)}),
        # ``/clear`` restarts the running total.
        AssistantMessage("m3", _usage(40, 1)),
        ResultMessage(0.0005, _usage(40, 7), {HAIKU: _model(0.0005, 40, 7)}),
    )
    assert [s["output_tokens"] for s in spans] == [50, 60, 7]
    assert [s["cost_usd"] for s in spans] == pytest.approx([0.001, 0.002, 0.0005])


def test_client_totals_carry_over_between_responses_but_not_reconnects():
    """``receive_response()`` ends at each result; the totals span the connection."""
    turns = [
        (AssistantMessage("m1", _usage(100, 1)), _model(0.001, 100, 50)),
        (AssistantMessage("m2", _usage(200, 1)), _model(0.003, 300, 110)),
        # After a reconnect the total starts again, here above the last one.
        (AssistantMessage("m3", _usage(400, 1)), _model(0.004, 400, 120)),
    ]

    class Client:
        _query = object()

    async def upstream(client):
        msg, total = turns.pop(0)
        yield msg
        yield ResultMessage(total["costUSD"], None, {HAIKU: total})

    receive = adapter._wrap_receive_response(upstream)
    client = Client()
    seen = []

    async def turn():
        async for _ in receive(client):
            pass

    for i in range(3):
        if i == 2:
            client._query = object()
        asyncio.run(turn())
        seen += [
            (s["input_tokens"], s["output_tokens"], round(s["cost_usd"], 9))
            for s in _llm()
        ]
    assert seen == [(100, 50, 0.001), (200, 60, 0.002), (400, 120, 0.004)]


def test_works_inside_the_callers_run_without_touching_its_outcome():
    async def upstream(*args, **kwargs):
        yield AssistantMessage("m1", _usage(1000, 1))
        yield ResultMessage(
            0.0035,
            _usage(1000, 500),
            {HAIKU: _model(0.0035, 1000, 500)},
            is_error=True,
        )

    async def go():
        with tracing.run("caller"):
            async for _ in adapter._wrap_module_query(upstream)(prompt="hi"):
                pass

    asyncio.run(go())
    spans = _llm()
    assert spans[0]["output_tokens"] == 500
    assert spans[0]["cost_usd"] == pytest.approx(0.0035)
    # MHQ-1914: the CLI exit status is not an outcome.
    assert tracing._get_last_trace()["trace"].get("success") is None


def test_a_zeroed_crash_result_keeps_the_streamed_values():
    spans = _run(
        AssistantMessage("m1", _usage(1000, 9)),
        ResultMessage(0, _usage(), {}, is_error=True),
    )
    assert (spans[0]["input_tokens"], spans[0]["output_tokens"]) == (1000, 9)
    assert spans[0]["cost_usd"] > 0


def test_an_aborted_query_keeps_the_streamed_values():
    with pytest.raises(RuntimeError):
        _run(AssistantMessage("m1", _usage(1000, 9)), error=RuntimeError("aborted"))
    assert [(s["input_tokens"], s["output_tokens"]) for s in _llm()] == [(1000, 9)]


def test_falls_back_to_usage_and_total_cost():
    spans = _run(
        AssistantMessage("m1", _usage(400, 1)),
        AssistantMessage("m2", _usage(600, 1)),
        ResultMessage(0.0035, _usage(1000, 500)),
    )
    assert len(spans) == 2
    assert _sum(spans, "input_tokens") == 1000
    assert _sum(spans, "output_tokens") == 500
    assert _sum(spans, "cost_usd") == pytest.approx(0.0035)


def test_never_exceeds_the_results_totals():
    spans = _run(
        AssistantMessage(None, _usage(700, 40)),
        AssistantMessage(None, _usage(700, 40)),
        ResultMessage(0.001, _usage(700, 40), {HAIKU: _model(0.001, 700, 40)}),
    )
    assert _sum(spans, "input_tokens") == 700
    assert _sum(spans, "output_tokens") == 40
    assert _sum(spans, "cost_usd") == pytest.approx(0.001)


def test_a_model_the_pricing_table_does_not_know():
    spans = _run(
        AssistantMessage("m1", _usage(1000, 1), model="my-gateway-model"),
        ResultMessage(
            0.01, _usage(1000, 500), {"gateway/alias": _model(0.01, 1000, 500)}
        ),
    )
    assert len(spans) == 1
    assert spans[0]["output_tokens"] == 500
    assert spans[0]["cost_usd"] == pytest.approx(0.01)


def test_a_malformed_result_is_ignored():
    spans = _run(
        AssistantMessage("m1", _usage(1000, 9)),
        ResultMessage(None, "x", {HAIKU: None}),
    )
    assert (spans[0]["input_tokens"], spans[0]["output_tokens"]) == (1000, 9)
    json.dumps(spans)
