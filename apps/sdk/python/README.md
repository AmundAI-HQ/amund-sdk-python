# Amund Python SDK

Verdict-first performance intelligence for production AI agents.

> **Upgrading from 0.9.x?** 0.10.0 is a breaking release: every public class,
> environment variable and wire name now uses the Amund name, with no aliases.
> See [Upgrading to 0.10.0](#upgrading-to-0100).

**Requires Python 3.11 or newer.** On Python 3.10 or older, `pip install amund` fails with
"No matching distribution found"; only `pip install -v amund` shows the real reason
(`requires-python >=3.11`).

## Install

```bash
pip install amund
```

With an adapter (installs the underlying provider SDK too):

```bash
pip install "amund[anthropic]"
pip install "amund[openai]"
pip install "amund[openai_agents]"
pip install "amund[langgraph]"     # also pulls langchain-core
pip install "amund[claude_agent_sdk]"
pip install "amund[all]"           # every adapter
```

The import name is `amund` (underscore) regardless of which extra
you install — `import amund`.

### Supported versions

Python 3.11+. We verify two versions of each framework — the declared floor
and the current latest. Versions between them are expected to work but are
not verified; below the floor is unsupported. The `latest` half is still
being built out (MHQ-930), so today only the floor is verified. Policy:
`engineering/SDK_VERSION_SUPPORT.md`.

The versions below are what CI installs and runs the adapter suite against
— not the widest version we believe works.

What is verified against the real installed package is the structural contract
— every adapter monkey-patches a method on someone else's class
(`Messages.create`, `Runner.run`, `ClaudeSDKClient.receive_response`, …), and
`tests/contract/` asserts those targets still exist on every PR. Without it an
upstream rename makes `install()` return `False` silently, and you get no
telemetry and no error.

Behavioural coverage is still mostly fixture-driven, so a green suite is weaker
evidence than it looks; cross-version coverage is MHQ-930.

| Framework          | Declared floor  | Tested in CI |
| ------------------ | --------------- | ------------ |
| `anthropic`        | `>=0.40.0`      | 0.86.0       |
| `openai`           | `>=1.50.0`      | 2.29.0       |
| `openai-agents`    | `>=0.15.0,<1.0` | 0.15.2       |
| `langgraph`        | `>=1.0`         | 1.2.2        |
| `langchain-core`   | `>=1.0`         | 1.4.0        |
| `claude-agent-sdk` | `>=0.1.0`       | 0.2.130      |

## Quick Start

```python
import amund

amund.init(api_key="mhq_xxxxx")  # pragma: allowlist secret

amund.record(
    agent="lead-qualifier",
    success=True,
    outcome="qualified",
    cost=0.043,
)
```

Or trace a multi-step run:

```python
with amund.run("lead-qualifier") as r:
    with amund.span("fetch-lead", "tool"):
        ...
    r.set_outcome(True, "qualified")
```

`record()`/`run()`/`span()`/`@trace_agent` all send real OpenTelemetry
spans over OTLP by default — see [Transport](#transport) below.

## Zero-config instrumentation

```bash
pip install "amund[anthropic]"
export AMUND_API_KEY=mhq_xxxxx
# your existing anthropic / openai / openai-agents / langgraph /
# claude-agent-sdk code is now traced — no amund.wrap() calls anywhere
```

When the SDK initializes, it scans `sys.modules` for installed
provider SDKs — and registers an import hook for ones imported later —
and calls each detected adapter's `install()`. Today that covers
`anthropic`, `openai` (raw clients, and libraries that drive one: LiteLLM's
OpenAI provider, Agno's `OpenAIChat`), `openai-agents` (imports as `agents`),
`langgraph`, and `claude-agent-sdk`. Priority rules: when both LangGraph and
generic LangChain are importable, only the LangGraph adapter installs; and the
raw OpenAI adapter does not record a call that a framework adapter already
records (an OpenAI Agents run, a LangChain `ChatOpenAI` call under the
callback handler), to avoid duplicate spans. `google-genai` and LiteLLM's
non-OpenAI providers are not covered: send those over OTLP. Opt out entirely with
`AMUND_DISABLE_AUTO_DETECT=1`; you can still call any adapter's
`install()`/`wrap()` directly.

The plain LangChain adapter (`AmundCallbackHandler`, for chains
outside a LangGraph graph) is **not** auto-installed — pass it via
`callbacks=[...]` explicitly (see below).

## Adapters

### Anthropic

```python
from amund.adapters import anthropic as av_anthropic
import anthropic

client = av_anthropic.wrap(anthropic.Anthropic())
# every messages.create call now emits an `llm` span automatically
response = client.messages.create(
    model="claude-sonnet-4-6",
    max_tokens=1024,
    messages=[{"role": "user", "content": "Qualify this lead..."}],
)
```

`wrap()` is idempotent and works whether or not auto-detect already
installed the adapter globally. Pass `summarize=True` (or use the
`summarize()` context manager per-call) to also emit a sibling
`memory` span.

### OpenAI

```python
from amund.adapters import openai as av_openai
import openai

client = av_openai.wrap(openai.OpenAI())
response = client.chat.completions.create(
    model="gpt-4.1",
    messages=[{"role": "user", "content": "Qualify this lead..."}],
)
```

Context segments (messages + tools) are captured automatically on
every call — no separate extraction step. `responses.create` is traced the
same way.

- **Streaming.** `stream=True` (and the `.stream()` helpers when the adapter
  is installed) records one `llm` span when the stream ends. Chat Completions
  only sends usage on a stream with `stream_options={"include_usage": True}`;
  without it the span has the model and output but no tokens
  (`metadata.usage_unavailable = true`).
- **Tools.** Your code runs the tools, so the adapter infers a `tool` span
  from the response that asked for a call and the next request that carries
  its result (`metadata.timing = "inferred"`: the span covers the gap between
  the two calls). A failed call records a failed `llm` span with the error.

### OpenAI Agents SDK, LangGraph, Claude Agent SDK

These three are auto-installed globally by zero-config detection (see
above) — no wrap call needed once the package is importable and
`AMUND_API_KEY` is set. To install manually (e.g. to control ordering,
or with auto-detect disabled):

```python
from amund.adapters import openai_agents, langgraph, claude_agent_sdk

openai_agents.install()      # patches agents.Runner.run / run_sync / run_streamed
langgraph.install()          # registers a callback handler globally with LangChain
claude_agent_sdk.install()   # patches ClaudeSDKClient.receive_response
```

Each emits an outer **agent** span, per-call **llm** + **tool** spans,
and adapter-specific spans (LangGraph: nested chain spans; OpenAI
Agents: **subagent.spawn**-shaped `handoff` spans; Claude Agent SDK: a
sub-agent launch is the `tool Agent` (or `Task`) span tagged
`metadata.askl_is_spawn = true`, with the sub-agent's own agent, tool and
llm spans nested under it. The Python adapter does not emit a span per
customer hook; failed tools carry the tool's error text).

### Plain LangChain (chains, LLMs, tools, retrievers)

Not auto-installed — attach `AmundCallbackHandler` via `callbacks`:

```python
from amund.adapters.langchain import AmundCallbackHandler

handler = AmundCallbackHandler("my-agent")
chain = SomeChain(..., callbacks=[handler])
```

Called inside an existing `amund.run()` context, the handler
appends child spans to that trace. Called standalone (no enclosing
`run()`), it auto-creates a trace that flushes when the outermost
chain completes — no `amund.run()` wrapper required.

## Linking runs to business records and versions

Tell Amund which business record a run handled and which version of your
agent produced it, so outcomes that arrive later (a ticket closed, a refund
issued) land on the right run and a change can be compared with what came
before.

```python
amund.init(api_key="mhq_xxxxx", agent_version="2.4.1")  # pragma: allowlist secret

with amund.run(
    "support-triage",
    record_keys={"zendesk_ticket": 4812},   # known up front...
    agent_version="2.5.0-rc1",              # ...overrides init() for this run
):
    amund.link_record("order_id", "A-1009")   # ...or discovered mid-run
    with amund.span("classify", "llm"):
        amund.set_prompt("triage", version=7)  # pinned to this span
    amund.set_prompt("summarise")              # no version: prompts kept in code
```

- **Record keys.** `link_record(key_type, key_value)` and `run(record_keys={...})`
  attach ids from your own systems. `key_type` is lower-cased and must match
  `^[a-z0-9][a-z0-9_.-]{0,63}$`; values are strings or ints, 1-256 characters.
  Up to 20 per run; a repeated `key_type` replaces its earlier value. Invalid
  keys are dropped and logged at debug level, never raised.
  **Use opaque ids, not personal data** such as email addresses.
- **`agent_version`.** Your own label (max 128 characters). `init(agent_version=...)`
  is the default for every run; `run(..., agent_version=...)` overrides it.
- **`set_prompt(name, version=None)`.** Records which named prompt a run used.
  Inside a `span()` the reference is pinned to that span. Up to 20 per run.
  Over OTLP a span carries one reference, so if several are set on the same
  span the last one wins there; the JSON path keeps them all.
- **Git revision.** Detected automatically from `AMUND_GIT_REVISION`,
  `GITHUB_SHA`, `CI_COMMIT_SHA`, `RAILWAY_GIT_COMMIT_SHA`,
  `VERCEL_GIT_COMMIT_SHA`, `RENDER_GIT_COMMIT`, `SOURCE_VERSION`, then
  `git rev-parse HEAD`, in that order. In a Docker image with no `.git`
  directory, inject it at build time:

  ```dockerfile
  ARG GIT_SHA
  ENV AMUND_GIT_REVISION=$GIT_SHA
  ```

  (`docker build --build-arg GIT_SHA=$(git rev-parse HEAD) .`)

- **`service.version`.** If `OTEL_RESOURCE_ATTRIBUTES` contains
  `service.version=...`, it is sent with every run. No code change needed.

Outside an open trace, `link_record()` and `set_prompt()` do nothing.

## Saying where a run stands (experimental)

Names and behaviour may change in a later release.

```python
with amund.run("refund-agent"):
    amund.mark_waiting("human")      # waiting inside this run
    decision = wait_for_approval()
```

- `mark_waiting(reason)`: the open run is waiting and will continue. `reason` is `"human"`, `"external"` or
  `"scheduled"`. Sent in the background right away. Closing the run ends the wait.
- `mark_ended_open()`: this run ends here with its work still open, and a later run picks it up. Sent when the run
  closes.
- `mark_done()`: the work is finished. Usually not needed, because a run that closes is read as finished. Use it to
  override an earlier `mark_ended_open()` or a pause an adapter recorded.

They act on the open run, do nothing without one, and never raise. The LangGraph and OpenAI Agents adapters record
`ended_open` for you when a run stops on an interrupt or a tool approval. A state you set yourself wins. Static
LangGraph breakpoints (`interrupt_before` / `interrupt_after`) need LangGraph 1.1.8 or later.

## Reporting outcomes by record key

When a business outcome lands after the run is over (a refund paid, a ticket
closed), report it against the record key you linked above. No trace id needed.

```python
amund.record_outcome_by_key(
    key_type="zendesk_ticket",
    key_value=4812,
    success=True,
    outcome="refunded",
)
```

- Pass `events=[{...}, ...]` to send many. They are sent in requests of at most 100.
- The SDK retries transient errors (HTTP 5xx, 429 and network errors), 3 attempts
  in all. It never retries a 4xx such as 422.
- Every event gets an `event_id`. Pass your own to dedupe on your side; otherwise
  the SDK generates one and keeps it the same on every retry, so a retry never
  writes the outcome twice.
- It never raises. On failure it logs a warning and returns `None`.

## Passing process context between services (opt-in)

To carry the run's `process_id` and record keys to another of your services,
add them to the W3C `baggage` header yourself. Amund never does this
automatically, because `baggage` travels to every service the request reaches.
Use it only on trusted internal calls.

```python
headers = amund.inject_process_baggage({})   # in the calling service
# ... send `headers` with your internal request ...
amund.extract_process_baggage(request_headers)  # in the receiving service
```

## Fetching hosted prompts

```python
import amund

prompt = amund.get_prompt("triage")                      # label="production"
prompt = amund.get_prompt("triage", version=3)           # or pin a version
same = amund.get_prompt("triage", if_none_match=prompt.etag)
if same.not_modified: ...                                   # 304, other fields are None
prompt = amund.get_prompt("triage", cache_ttl=60)        # optional in-memory cache
```

`get_prompt` is a thin GET: no retries, no fallback. Inside an open run it also links that run to
the fetched prompt version (`link_source="fetch"`), so the trace shows which version ran; pass
`link=False` to opt out. A cache hit links too, a 304 links via the SDK's own cached copy, and with
no open run nothing happens. If you also call `set_prompt` for the same name, version and span, one
reference is kept. It raises `PromptAccessError` (403, the key needs the
`prompts:read` scope), `PromptNotFoundError` (404) and `PromptRateLimitError` (429, `.retry_after`);
network failures raise `httpx`'s transport errors.

We recommend caching in some form so Amund is not on your request hot path. You have three options:

1. **Call the API directly** on every use (the default). Responses carry `Cache-Control: max-age=30`.
2. **Use your own cache**, with a bundled fallback prompt if you want one.
3. **Pass `cache_ttl`** (seconds) for a small process-local LRU. A fresh entry is returned without a
   request; a stale one is revalidated with `If-None-Match` (a 304 refreshes it). Errors are never
   masked by stale data, so keep your own fallback if you want one. `None` or `0` (the default)
   uses no cache, and passing your own `if_none_match` bypasses it.
   `configure_prompt_cache(max_entries=256)` sets the size and `clear_prompt_cache()` empties it.

## Capturing logs alongside agent traces

If you already use stdlib `logging` or `structlog`, you can ship every
log line to Amund with one line of config. Each record is
auto-correlated with the active trace (the one entered via
`amund.run()`, `@amund.trace_agent`, or any active
`amund.span(...)`) and appears under the trace's **Logs** tab on
the dashboard.

The shim re-uses the SDK's batched transport — no blocking I/O on your
hot path.

### Stdlib `logging`

```python
import logging
import amund
from amund.logging import AmundHandler

amund.init(api_key="mhq_xxxxx")  # pragma: allowlist secret
logging.basicConfig(level=logging.INFO, handlers=[AmundHandler()])
```

### `structlog`

```python
import structlog
import amund
from amund.logging import structlog_processor

amund.init(api_key="mhq_xxxxx")  # pragma: allowlist secret
structlog.configure(processors=[structlog_processor, structlog.processors.JSONRenderer()])
```

Log lines emitted outside any trace context still flow to Amund — they
just won't be correlated to a specific trace. Errors inside the
handler / processor are absorbed and never propagate into your
`logger.info(...)` call.

## Cost

`cost_usd` is computed automatically from the model + token counts on
every `llm` span the adapters above emit, using a bundled pricing
table — no separate call needed. `record()` doesn't auto-compute —
pass `cost` yourself if you have it.

## Transport

`run()`/`span()`/`trace_agent`/`record()` emit real OpenTelemetry spans
— `TracerProvider` / `BatchSpanProcessor` / `TraceIdRatioBased` sampler
— over OTLP (protobuf+gzip). This is a **core dependency**
(`opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http`), not an
optional extra — every install speaks OTLP. `track()`/`batch_track()`
are a lower-level, non-trace-shaped escape hatch of their own — prefer
`record()`.

Spans go to the Amund API at `https://api.amundai.com` by default. Set `AMUND_ENDPOINT`
(or `init(endpoint=...)`) to send elsewhere.

## PII Redaction

The SDK ships with PII redaction **on by default**. Span attributes and
event payloads are scrubbed inside your process before any data leaves
for the Amund ingest endpoint. You can opt out per-pattern, opt out
entirely, or extend the catalogue with your own regex.

### What gets redacted by default

| Pattern key         | Matches                                                                                                                                                                                                               | Replacement              |
| ------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------ |
| `api_key_prefixed`  | `sk-…`, `sk_live_…`, `sk_test_…`, `mhq_…`, GitHub PATs (`ghp_…`/`gho_…`/…), Slack tokens (`xoxb-…`), AWS access keys (`AKIA…`/`ASIA…`/…)                                                                              | `[REDACTED:api_key]`     |
| `jwt`               | Three-segment base64url tokens (`eyJ…`)                                                                                                                                                                               | `[REDACTED:jwt]`         |
| `credit_card`       | 13-19 digit groups passing the Luhn checksum                                                                                                                                                                          | `[REDACTED:credit_card]` |
| `email`             | RFC-5322-ish address regex                                                                                                                                                                                            | `[REDACTED:email]`       |
| `phone_us`          | US-format phone numbers                                                                                                                                                                                               | `[REDACTED:phone]`       |
| `phone_e164`        | International E.164 phone numbers                                                                                                                                                                                     | `[REDACTED:phone]`       |
| `ssn_us`            | US Social Security numbers (`999-99-9999`)                                                                                                                                                                            | `[REDACTED:ssn]`         |
| `ip_address`        | IPv4 / IPv6 — **disabled by default**, opt-in                                                                                                                                                                         | `[REDACTED:ip]`          |
| `aadhaar_in`        | Indian Aadhaar numbers: 12 digits, together or in groups of four, passing the Verhoeff checksum                                                                                                                       | `[REDACTED:aadhaar]`     |
| `pan_in`            | Indian PANs (`ABCPE1234F`) with a valid holder letter                                                                                                                                                                 | `[REDACTED:pan]`         |
| `secret_assignment` | Key-context secret assignments: `password=`, `client_secret:`, `authorization: Bearer …`, `PGPASSWORD=` and similar. Excludes token _counts_ (`input_tokens=`, `max_tokens=`) — those are telemetry, not credentials. | `[REDACTED:secret]`      |

### Configuring redaction

```python
import amund

amund.init(
    api_key="mhq_xxxxx",  # pragma: allowlist secret
    # All four kwargs below are optional; defaults are shown.
    redaction_enabled=True,
    redaction_disabled_patterns=None,    # e.g. ["email", "phone_us"]
    redaction_extra_patterns=None,       # e.g. [r"INTERNAL-\w+"]
)
```

- `redaction_enabled=False` turns OFF every built-in pattern at the SDK
  layer. **The server-side mandatory floor still applies** —
  `api_key_prefixed`, `jwt`, `credit_card`, and `ssn_us` are rewritten
  on ingest regardless of SDK configuration. Opting out shifts _where_
  redaction happens, it does not remove it.
- `redaction_disabled_patterns` lets you skip individual non-mandatory
  keys (`email`, `phone_us`, `phone_e164`, `aadhaar_in`, `pan_in`). Trying to
  disable a mandatory pattern raises `ValueError` at `init()`.
- `redaction_extra_patterns` accepts up to 10 customer regex strings
  (each ≤ 256 chars). Each must compile via `re.compile()`; matches are
  replaced with `[REDACTED:custom]`. Built-in patterns run before extra
  patterns, so a custom regex sees the already-redacted text. Add
  `"phone_in"` (Indian mobiles without +91, such as `98765 43210`),
  `"upi_in"` (UPI IDs) or `"ip_address"` to the list to turn on those
  built-in patterns. They
  are off by default and don't count towards the 10.

### What is NOT touched

Non-string leaves (numbers, booleans, `None`, opaque objects) pass
through untouched. Span IDs, timestamps, durations, token counts, and
other metadata are never redacted.

### Span attribute keys

Every OTLP span and resource attribute the SDK emits is under the `amund.*`
namespace (for example `amund.span_type`, `amund.cost_usd`, `amund.agent`,
`amund.outcome.success`, `amund.framework`, `amund.source`, and the resource
attribute `amund.sdk.version`). The keys older SDK versions used, and the new
key for each, are listed in the [CHANGELOG](CHANGELOG.md) (0.9.1 and 0.10.0).

### MCP structured-content capture (opt-in, manual helper)

MCP capture is **off by default** and currently requires an **explicit manual
helper call** (there is no MCP auto-instrumentation yet). Enable it with either:

- `AMUND_CAPTURE_MCP_STRUCTURED_CONTENT=true` in the environment, or
- `amund.init(capture_mcp_structured_content=True)` (explicit `True`/`False`
  overrides the environment variable).

```python
import amund

attrs = amund.capture_mcp_tool_result(
    mcp_result,
    span_metadata=span_meta,  # optional: merges captured mcp.* keys in place
)
```

Key guardrails:

- **Audit-only / non-evidence:** Captured `mcp.*` fields (including
  `mcp.task.status` and `mcp.structured_content`) are inert telemetry for audit
  and debugging only — **never** evidence of success, business outcome, or task
  completion.
- **Truncation marker:** Serialized JSON payloads exceeding `max_bytes`
  (default `16384` UTF-8 bytes) end with `...[truncated]` (not valid JSON) and
  set `mcp.capture.truncated: true`.
- **Task handle validation:** `mcp.task.status` and `mcp.task.status_at` (and
  implicit task `arguments`) are only captured when `task_id` is a valid opaque
  identifier (`<= 128` chars, URL schemes rejected).
- **Edge redaction always on:** Captured `mcp.*` values pass through SDK edge
  redaction even before `amund.init()` is called.

## Docs

Full reference — every adapter, all `init()` options, configuration,
troubleshooting — lives at **[docs.amundai.com](https://docs.amundai.com)**.
This README stays a quickstart.

## Naming

The PyPI project and the import name are both `amund`. The npm package for
the TypeScript SDK is `@amundai/sdk`.

## Upgrading to 0.10.0

0.10.0 finishes the move to the Amund name. It is a clean break: the old names
are gone, not deprecated.

```bash
pip install --upgrade "amund>=0.10.0"   # same extras: "amund[anthropic]" etc.
```

- Rename the public classes: `AmundCallbackHandler`
  (`amund.adapters.langchain`), `AmundHandler` (`amund.logging`) and
  `AmundClient` (`amund.client`).
- Set `AMUND_*` environment variables (`AMUND_API_KEY`, `AMUND_ENDPOINT`,
  `AMUND_DISABLED`, ...). Variables with the old prefix are no longer read: a
  deployment that sets only those runs with the SDK switched off.
- Send to `https://api.amundai.com` (the default) or your own
  `AMUND_ENDPOINT`. The old alias host is no longer built in.
- The SDK sends only Amund wire names (`amund.*` attributes, `X-Amund-*`
  headers, User-Agent `amund-python/<version>`, instrumentation scope `amund`).
  If you read the SDK's spans or logs yourself, switch to these names.

The [CHANGELOG](CHANGELOG.md) lists every old and new name.
