"""``from claude_agent_sdk import query`` before ``amund.init()`` must be traced.

The adapter used to rebind the name ``claude_agent_sdk.query``. Code that had
already imported the function kept the original, so its runs arrived without a
single model call and nothing said so. These tests hold the real package's
``query`` from before ``install()``, the way customer modules do.
"""

from __future__ import annotations

import asyncio
import functools
import inspect

import pytest

from amund import tracing
from amund.adapters import claude_agent_sdk as adapter

pytest.importorskip("claude_agent_sdk")

from claude_agent_sdk import (  # noqa: E402
    AssistantMessage,
    ResultMessage,
    TextBlock,
    query,
)
from claude_agent_sdk._internal.client import InternalClient  # noqa: E402

# Made once, at import, like a module-level helper in a customer's app.
partial_query = functools.partial(query, prompt="What is the capital of France?")


def _messages():
    answer = AssistantMessage(
        content=[TextBlock(text="Paris.")], model="claude-haiku-4-5-20251001"
    )
    answer.usage = {"input_tokens": 10, "output_tokens": 5}  # no field in 0.1.0
    yield answer
    yield ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=False,
        num_turns=1,
        session_id="s",
        total_cost_usd=0.01,
    )


@pytest.fixture
def upstream(monkeypatch):
    """The real ``query()`` over a stubbed CLI, starting from no adapter."""
    seen: list[dict] = []

    async def process_query(self, **kwargs):
        seen.append(kwargs)
        for message in _messages():
            yield message

    monkeypatch.setattr(InternalClient, "process_query", process_query)
    adapter.uninstall()
    yield seen
    adapter.uninstall()
    adapter.install()


def _run(call, **kwargs):
    async def go():
        with tracing.run("caller"):
            return [m async for m in call(**kwargs)]

    return asyncio.run(go())


def _llm_spans():
    return [s for s in tracing._get_last_trace()["spans"] if s["type"] == "llm"]


@pytest.mark.parametrize(
    "call, kwargs",
    [(query, {"prompt": "hi"}), (partial_query, {})],
    ids=["imported name", "partial made before init"],
)
def test_query_imported_before_install_is_traced(upstream, call, kwargs):
    assert adapter.install()

    messages = _run(call, **kwargs)

    assert len(messages) == 2
    assert len(upstream) == 1
    assert len(_llm_spans()) == 1


def test_query_reached_through_the_module_is_traced_once(upstream):
    import claude_agent_sdk

    assert adapter.install()
    assert adapter.install()  # every init() calls it again

    _run(claude_agent_sdk.query, prompt="hi")

    assert len(_llm_spans()) == 1


def test_query_keeps_its_identity_signature_and_kind(upstream):
    import claude_agent_sdk

    before = inspect.signature(query)
    assert adapter.install()

    assert claude_agent_sdk.query is query
    assert inspect.signature(query) == before
    assert inspect.isasyncgenfunction(query)


def test_bad_arguments_still_fail_the_way_upstream_fails(upstream):
    assert adapter.install()

    with pytest.raises(TypeError, match="prompt"):
        _run(query)


def test_stopping_early_keeps_the_step(upstream):
    assert adapter.install()

    async def go():
        with tracing.run("caller"):
            stream = query(prompt="hi")
            async for _ in stream:
                break
            await stream.aclose()

    asyncio.run(go())

    assert len(_llm_spans()) == 1


def test_uninstall_stops_tracing_the_held_function(upstream):
    assert adapter.install()
    adapter.uninstall()

    assert len(_run(query, prompt="hi")) == 2
    assert _llm_spans() == []
    assert not hasattr(query, "__wrapped__")
