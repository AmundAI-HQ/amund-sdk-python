"""The SDK says when it was an exception, not the developer, that set ``False``.

``success_source="exception"`` travels beside ``success=False`` only when the SDK
set that value itself. The value on the wire is the same as before the marker.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import amund
from amund import tracing
from amund._internal.redaction import RedactionConfig, redact_event
from amund.adapters import claude_agent_sdk
from amund.otel_provider import _redact_attr, _span_dict_to_otel_attributes

pytestmark = pytest.mark.req("OVE-31")


class Boom(Exception):
    pass


@pytest.fixture(autouse=True)
def _clean():
    amund._reset_for_testing()
    tracing._active_trace.set(None)
    yield
    tracing._active_trace.set(None)
    amund._reset_for_testing()


def sent() -> tuple[object, object]:
    """(success, success_source) of the last run, the same on both transports."""
    entry = tracing._get_last_trace()
    trace = entry["trace"]
    root = next(s for s in entry["spans"] if not s.get("parent_span_id"))
    attrs = _span_dict_to_otel_attributes(
        root, trace, entry.get("resource") or {}, is_root=True, max_field_bytes=65536
    )
    got = trace.get("success"), trace.get("success_source")
    assert got == (
        attrs.get("amund.outcome.success"),
        attrs.get("amund.success_source"),
    )
    return got


CRASH = (False, "exception")
DECLARED_FAILURE = (False, None)


# --- run() -----------------------------------------------------------------


def test_run_that_raises_is_a_crash():
    with pytest.raises(Boom), amund.run("a"):
        raise Boom
    assert sent() == CRASH


def test_run_that_raises_inside_a_coroutine_is_a_crash():
    async def main():
        with amund.run("a"):
            await asyncio.sleep(0)
            raise Boom

    with pytest.raises(Boom):
        asyncio.run(main())
    assert sent() == CRASH


@pytest.mark.parametrize("exc", [KeyboardInterrupt, SystemExit, GeneratorExit])
def test_run_that_is_interrupted_is_a_crash(exc):
    with pytest.raises(exc), amund.run("a"):
        raise exc
    assert sent() == CRASH


def test_cancelled_run_is_a_crash():
    async def main():
        async def work():
            with amund.run("a"):
                await asyncio.sleep(60)

        task = asyncio.create_task(work())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert sent() == CRASH


def test_run_inside_a_generator_that_raises_is_a_crash():
    def gen():
        with amund.run("a"):
            yield 1
            raise Boom

    with pytest.raises(Boom):
        list(gen())
    assert sent() == CRASH


def test_run_inside_an_async_generator_that_raises_is_a_crash():
    async def gen():
        with amund.run("a"):
            yield 1
            raise Boom

    async def main():
        async for _ in gen():
            pass

    with pytest.raises(Boom):
        asyncio.run(main())
    assert sent() == CRASH


@pytest.mark.parametrize("through_handle", [True, False])
@pytest.mark.parametrize("value", [True, False])
def test_a_declared_outcome_wins_over_a_later_exception(through_handle, value):
    with pytest.raises(Boom), amund.run("a") as r:
        (r.set_outcome if through_handle else amund.set_outcome)(value)
        raise Boom
    assert sent() == (value, None)


def test_set_error_is_the_developers_word_even_if_the_run_then_raises():
    with pytest.raises(Boom), amund.run("a") as r:
        r.set_error("refused")
        raise Boom
    assert sent() == DECLARED_FAILURE


def test_declared_failure_and_clean_exit_send_no_marker():
    with amund.run("a") as r:
        r.set_outcome(False)
    assert sent() == DECLARED_FAILURE
    with amund.run("a"):
        pass
    assert sent() == (None, None)


def test_a_caught_exception_is_not_a_crash():
    with amund.run("a"):
        try:
            raise Boom
        except Boom:
            pass
    assert sent() == (None, None)


# --- @trace_agent ----------------------------------------------------------


def test_decorated_function_that_raises_is_a_crash():
    @amund.trace_agent
    def agent():
        raise Boom

    with pytest.raises(Boom):
        agent()
    assert sent() == CRASH


@pytest.mark.parametrize("value", [True, False])
def test_decorated_function_keeps_a_declared_outcome(value):
    @amund.trace_agent
    def agent():
        amund.set_outcome(value)
        raise Boom

    with pytest.raises(Boom):
        agent()
    assert sent() == (value, None)


# --- framework adapters ----------------------------------------------------


def _fail_root_chain(handler, before=lambda: None):
    root = uuid.uuid4()
    handler.on_chain_start({"id": ["langgraph", "g", "G"]}, {}, run_id=root)
    before()
    handler.on_chain_error(Boom("boom"), run_id=root)


def _langchain_handler():
    pytest.importorskip("langchain_core")
    from amund.adapters.langchain import AmundCallbackHandler

    return AmundCallbackHandler(agent_name="a")


def _langgraph_handler():
    pytest.importorskip("langgraph")
    from amund.adapters.langgraph import LangGraphCallbackHandler

    return LangGraphCallbackHandler(agent_name="a")


@pytest.mark.parametrize("make", [_langchain_handler, _langgraph_handler])
def test_framework_error_on_a_run_the_handler_opened_is_a_crash(make):
    _fail_root_chain(make())
    assert sent() == CRASH


@pytest.mark.parametrize("make", [_langchain_handler, _langgraph_handler])
def test_failure_declared_inside_the_framework_stays_the_developers(make):
    _fail_root_chain(make(), before=lambda: amund.set_outcome(False))
    assert sent() == DECLARED_FAILURE


def test_langgraph_interrupt_is_not_a_crash():
    handler = _langgraph_handler()
    from langgraph.errors import GraphInterrupt

    root = uuid.uuid4()
    handler.on_chain_start({"id": ["langgraph", "g", "G"]}, {}, run_id=root)
    handler.on_chain_error(GraphInterrupt(), run_id=root)
    assert sent() == (None, None)


def _claude_query(fail: bool):
    async def query(**_kwargs):
        yield SimpleNamespace(session_id="s")
        if fail:
            raise Boom

    return claude_agent_sdk._wrap_module_query(query)


def test_claude_agent_sdk_stream_that_raises_is_a_crash():
    async def main():
        async for _ in _claude_query(fail=True)(prompt="hi"):
            pass

    with pytest.raises(Boom):
        asyncio.run(main())
    assert sent() == CRASH


def test_claude_agent_sdk_stream_closed_early_keeps_false_and_is_not_the_developers():
    async def main():
        gen = _claude_query(fail=False)(prompt="hi")
        async for _ in gen:
            break
        await gen.aclose()

    asyncio.run(main())
    assert sent() == CRASH


@pytest.fixture
def openai_agents():
    pytest.importorskip("agents")
    from amund.adapters import openai_agents as adapter

    adapter.uninstall()
    adapter.install()
    yield
    tracing._active_trace.set(None)
    adapter.uninstall()


@pytest.mark.parametrize("mode", ["sync", "async", "streamed"])
def test_openai_agents_model_error_is_a_crash(openai_agents, mode):
    from agents import Agent, Model, Runner

    class Failing(Model):
        async def get_response(self, *a, **k):
            raise Boom

        async def stream_response(self, *a, **k):
            raise Boom
            yield

    agent = Agent(name="a", model=Failing())

    async def main():
        if mode == "async":
            await Runner.run(agent, "hi")
        else:
            async for _ in Runner.run_streamed(agent, "hi").stream_events():
                pass

    with pytest.raises(Boom):
        Runner.run_sync(agent, "hi") if mode == "sync" else asyncio.run(main())
    assert sent() == CRASH


def _sdk_client(is_async: bool, **resources):
    """A stand-in client; the wrappers pick sync or async from the class name."""
    create = AsyncMock(side_effect=Boom) if is_async else Mock(side_effect=Boom)
    name = "AsyncResource" if is_async else "Resource"
    resource = type(name, (), {"create": staticmethod(create)})()
    return type(name, (), {k: v(resource) for k, v in resources.items()})()


@pytest.mark.parametrize("is_async", [False, True])
@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_wrapped_client_that_raises_is_a_crash(provider, is_async):
    from amund.adapters import anthropic as av_anthropic
    from amund.adapters import openai as av_openai

    if provider == "openai":
        client = _sdk_client(is_async, chat=lambda r: SimpleNamespace(completions=r))
        create = av_openai.wrap(client).chat.completions.create
    else:
        client = _sdk_client(is_async, messages=lambda r: r)
        create = av_anthropic.wrap(client).messages.create

    async def main():
        await create(model="m", messages=[], max_tokens=1)

    with pytest.raises(Boom):
        if is_async:
            asyncio.run(main())
        else:
            create(model="m", messages=[], max_tokens=1)
    assert sent() == CRASH


@pytest.mark.parametrize("is_async", [False, True])
def test_google_genai_call_that_raises_is_a_crash(is_async):
    pytest.importorskip("google.genai")
    from amund.adapters import google_genai

    if is_async:
        call = google_genai._trace_scope_async(AsyncMock(side_effect=Boom))
    else:
        call = google_genai._trace_scope_sync(Mock(side_effect=Boom))
    with pytest.raises(Boom):
        asyncio.run(call(None)) if is_async else call(None)
    assert sent() == CRASH


# --- redaction ---------------------------------------------------------------


def test_a_customer_pattern_never_rewrites_the_marker():
    """A rewritten marker is refused by the API, and the whole batch with it."""
    config = RedactionConfig.build(extra_patterns=[r"\b[a-z0-9]{8,}\b"])
    assert _redact_attr("amund.success_source", "exception", config) == "exception"
    event = {"traces": [{"trace": {"success": False, "success_source": "exception"}}]}
    assert redact_event(event, config)["traces"][0]["trace"] == {
        "success": False,
        "success_source": "exception",
    }
