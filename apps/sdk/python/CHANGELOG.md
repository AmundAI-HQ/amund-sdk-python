# Changelog

All notable changes to `amund` (published as `morse-ai` up to 0.9.0) are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

The Python and TypeScript SDKs version **independently** — they share `0.4.0` as
their first public release because they reached feature parity there, not
because they are released in lockstep. Expect the numbers to diverge.

## [Unreleased]

### Added

- **A crash is told apart from a failure you declared.** When an exception ends a run and you set no outcome, the SDK
  still records the run as failed, and now also says that the exception set it. If you call `set_outcome` or `set_error`
  first, your value is kept and nothing is added. Success rates do not change.

### Fixed

- **Importing `query` before `amund.init()` no longer loses your Claude Agent SDK calls.** With
  `from claude_agent_sdk import query` above `amund.init()`, runs arrived with no model calls, tokens or cost, and no
  warning. The import order no longer matters.
- **Stopping a Claude Agent SDK `query()` early keeps its step.** If you left the loop before the last message, the step
  could be recorded after the run had closed, and was lost.
- **Claude Agent SDK runs show the real output tokens and cost.** The adapter read usage from assistant messages, which
  carry a partial output count, so a run of 1,000 input and 500 output tokens showed 1 output token and almost no cost.
  Tokens and cost now match Claude's `ResultMessage`, per model, including sub-agents and cache. Model calls that Claude
  counts but does not stream, such as compaction, appear as one extra step per model. A query stopped before its result
  keeps the partial counts.
- **A Claude response that arrives as several messages is one step.** Text followed by a tool call was recorded as two
  steps, each with the full input tokens.
- **Claude Agent SDK steps that read from the prompt cache are no longer priced too low.** Cached tokens were taken out
  of the input twice, so the uncached input was often priced at zero.

## [0.13.12] — 2026-12-31

### Fixed

- **Plain LangChain chat calls are now broken down by source.** `AmundCallbackHandler` sent the whole prompt as one piece
  of text, so the Context page showed 0% attributed and could not say how much the system prompt, chat history or tool
  definitions used. Chat calls now send that breakdown, as LangGraph already did. Their recorded input is a list of
  messages (`{"messages": [...]}`) instead of one joined string (`{"prompts": [...]}`).
- **Order numbers in record keys are no longer mistaken for phone or card numbers.** Redaction took most 10-digit numbers
  for US phone numbers and about 1 in 10 numbers of 13 to 19 digits for cards, so different orders reached Amund as the
  same `[REDACTED:phone]` or `[REDACTED:credit_card]` and results could not be matched to runs. In a record key, a plain
  10-digit number and an Amazon order number (`123-1234567-1234567`) are now sent as they are, and a long number is
  removed only if it also has the prefix and length of a real card. Phone numbers written with `+`, spaces or punctuation
  are still removed, as are US Social Security numbers, emails, secrets and your own patterns. If one of those changes a
  record key, the SDK now warns once and names the key type.
- **Prompts and user metadata stay readable when an email comes right after a line break or an accented letter.**
  Redaction left broken JSON there, such as `"Hi\[REDACTED:email]"`, and Amund cannot read a payload like that. The same
  values are removed as before.

### Security

- **IDs in runs sent as JSON are redacted by the same rules as other runs.** This affects only processes that set
  `AMUND_LEGACY_TRANSPORT=1`. Personal data in `user_metadata` names is removed, not only in the values. IDs passed as
  numbers are checked too. Values that look like an Aadhaar number or a PAN are now kept in these ID fields and in
  `user_metadata`, because order numbers can look the same.

## [0.13.11] — 2026-12-26

### Security

- Indian Aadhaar numbers and PANs are now redacted by default. Aadhaar needs a valid check digit, but about 1 in 10
  other 12-digit numbers pass it too. If that hits your own IDs, turn it off with `redaction_disabled_patterns=["aadhaar_in"]`,
  and in your workspace's Redaction settings.
- Two more kinds of Indian personal data can be redacted if you turn them on: mobile numbers written without +91, such as
  `98765 43210`, and UPI IDs. Pass their names beside your own patterns: `redaction_extra_patterns=["phone_in", "upi_in"]`.
  They are off by default because two 5-digit numbers side by side look like a mobile number.

## [0.13.10] — 2026-12-26

### Fixed

- **A sign-in page or proxy in front of Amund no longer looks like a successful send.** A redirect or a web page used to
  count traces and logs as sent. They are now counted as dropped, with a warning that says what came back.
  `record_outcome_by_key()` still returns `None` and `get_prompt()` raises `PromptError`, both with the same plain reason.

### Security

- Trace uploads no longer follow redirects, so a redirect cannot send your trace data to another host.

## [0.13.9] — 2026-12-25

### Security

- Redaction now removes the whole credential from `Basic`, `Token`, `ApiKey` and `Digest` authorization headers. It took
  the scheme word and left the credential. The same goes for secrets in printed Python dictionaries and bytes, and for
  values with escaped quotes in JSON inside a string.

### Changed

- **Log lines are sent in batches.** `amund.log()` used to make one request per line and wait for it, and `AmundHandler`
  sent a steady stream almost one line at a time. Both now share a batch every `flush_interval` (2 seconds), so busy
  logs stay inside your plan's request limits. In a short-lived process or serverless function, call `amund.flush()`
  before returning, as for traces.

### Fixed

- **A refused log line is no longer lost silently.** It is retried, then counted in `delivery_stats()`, and the warning
  repeats Amund's message: which limit was reached and when it resets.
- The warning for refused traces repeats Amund's message too.
- Secrets inside custom objects (dataclasses, Pydantic models) are redacted in events and logs. Only strings, lists and
  dictionaries were.
- Logs are sent from worker processes that were forked after `amund.init()`, such as gunicorn with `--preload`.

## [0.13.8] — 2026-12-24

### Security

- Redaction now removes everything under a secret-named key such as `credentials` when the JSON was shortened or sits
  inside a string, and a secret value that was cut before its closing quote. A field named only `token` is redacted
  when its value looks like a credential; token counts and log-prob words are kept.

### Fixed

- **A slow answer from Amund is no longer reported as lost traces.** The SDK gave up after 4 seconds, although Amund
  often saved the spans moments later. It now waits up to 10 seconds for an answer. Reaching Amund, retries and process
  exit keep the 4-second limit. If no answer comes, the warning and `last_export_error` in `delivery_stats()` say the spans
  may have been received.
- **LangGraph: a run that stops at a static breakpoint (`interrupt_before` or `interrupt_after`) is recorded as
  `ended_open`** (experimental), like one that stops on `interrupt()`. Needs a LangGraph version that reports pauses
  (1.1.8 or later) and the automatic instrumentation; on older versions such a run still looks finished.
- LangGraph no longer logs a callback error for the Amund handler each time a graph pauses or resumes.
- **OpenAI Agents: parallel calls to the same tool are each recorded.** Some were lost, or saved with another call's
  input and start time.

## [0.13.7] — 2026-12-24

### Fixed

- **Spans lost because the sending queue is full are now counted.** They were discarded without a word. They now
  show in `spans_dropped` with `last_export_error` set to `queue_full`, and log a warning. `queued` now includes
  spans waiting to be sent. The queue holds 2,048 spans by default; set `AMUND_MAX_QUEUE_SIZE` to raise it.

## [0.13.6] — 2026-12-24

### Security

- Redaction now also covers the error text in a failed step's status.

### Added

- **Run state (experimental): `amund.mark_waiting(reason)`, `amund.mark_done()` and
  `amund.mark_ended_open()`.** They tell Amund whether the open run is waiting (`"human"`,
  `"external"` or `"scheduled"`), finished, or ending with its work still open. `mark_waiting` is
  sent in the background right away; the other two are sent with the root span. An invalid reason
  is dropped with a one-time warning. With no open run they do nothing. Names and behaviour may
  still change.
- **LangGraph and OpenAI Agents: a run that stops on an interrupt or a tool approval is recorded as
  `ended_open`**, unless your code set a state itself or the run failed. A handoff
  (`Command(graph=Command.PARENT)`) is not an interrupt.
- The run's root span carries `amund.run.root` (experimental). A run that continues a trace from an
  incoming `traceparent` does not carry it.

### Fixed

- A span whose parent never closed is now attached to the run's root span instead of to a
  placeholder parent, which made it look like a second root.
- **A Strands swarm or graph that ends as failed is now recorded as failed.** Strands reports it only in the
  result it returns, so a swarm stopped by its own handoff, iteration or time limit looked like a run that
  finished. The run now shows as failed, with the reason (for example `Max handoffs reached: 3`).

## [0.13.5] — 2026-12-24

### Fixed

- **`flush()` and `delivery_stats()` now cover traces.** Runs are sent by a separate exporter that neither
  one looked at, so a rejected key left `flush()` returning `True` and every counter at zero. Sent, dropped and
  in-flight spans are now counted, `last_export_error` says why (for example `HTTP 401`), and `flush()` returns
  `False` when a trace was not delivered.

## [0.13.4] — 2026-12-24

### Fixed

- **An API key with a hidden or masked character is reported at start-up.** A key copied while masked
  (`mhq_ab••••`), or with a zero-width space in it, crashed the sending thread. The SDK now logs one warning,
  without the key, and stays off, as it already did for a space or line break.

## [0.13.3] — 2026-12-24

### Fixed

- A long value that also holds a large secret keeps its text. In 0.13.2 the text after the secret was
  shortened too much, sometimes to nothing (amund-agile#653).

## [0.13.2] — 2026-12-23

### Security

- Redaction runs before a long value is shortened, covers more key formats, and
  covers objects and lists under a secret-named key.

### Fixed

- **LangChain and LangGraph tool calls are recorded as data, not display text** (amund-agile#630).
  Tool arguments used to be stored as Python text (`"{'order_id': 'ord_42'}"`) and results as the text
  of the whole `ToolMessage`, including its `tool_call_id`. Arguments are now a dict, and the result is
  the content the model sees; a failed tool message also keeps `"status": "error"`. Inline media in
  tool payloads is replaced by a placeholder. Values that JSON cannot hold are still stored as text.
- **OpenAI Agents: a tool called without arguments records `{}`** instead of no input, so it no longer
  looks like missing data.
- **OpenAI Agents: a shortened payload is always flagged** with `"_truncated": true`
  (amund-agile#649). A long list used to be cut with no sign that anything was missing.

## [0.13.1] — 2026-12-23

### Fixed

- Media bytes in model outputs are now replaced with blob stubs, like media in inputs
  (amund-agile#645): Chat Completions assistant `audio.data`, Responses
  `image_generation_call.result` and `output_audio` parts, and Images API `b64_json`.
  The transcript, id, revised prompt and other fields are kept, and are scanned for
  further media. A field counts as media bytes if it is a data URI or decodes as base64
  (whitespace, the URL-safe alphabet and missing padding are accepted).

## [0.13.0] — 2026-12-23

### Added

- **Inline images, audio and files are replaced by a small placeholder before sending.** Base64 parts in
  OpenAI (Chat Completions and Responses), Anthropic, Gemini and LangChain inputs become
  `{"type": "blob", "modality", "mime_type", "amund.bytes", "amund.stripped": true}`. No content and no
  hash leave your app. Before, one large screenshot could push a batch over the size limit and every
  trace in it was lost. Gemini `inline_data` used to be dropped; it now shows as a placeholder.
- **`delivery_stats()`** returns what the SDK has sent, dropped, queued and in flight, and the last
  export error. **`flush()` now returns `True`** when everything was sent before the timeout, `False`
  otherwise. It still never raises.
- **`release=`** on `init()`, `run()` and `TracedRun`: an alias of `agent_version`. Passing both with
  different values raises `ValueError` before anything is sent.
- **MCP tool results, behind a flag.** With `AMUND_CAPTURE_MCP_STRUCTURED_CONTENT=true` (or
  `init(capture_mcp_structured_content=True)`), MCP `structuredContent`, task handles and the
  `traceparent` in `_meta` are captured and redacted. Off by default.

### Changed

- **LangGraph message lists are sent as lists.** Before, list content was sent as one Python `repr`
  string. Code that reads `input_data` from the API sees the structured list now.

- **URL paths are no longer recorded by default.** Web request steps kept the path of the address,
  such as `/users/42`. Paths can hold IDs, email addresses and secrets: Slack webhook and Telegram
  bot URLs carry their token in the path, and redaction doesn't catch those. Steps now show the
  method, host and status only. To keep recording paths, set `AMUND_CAPTURE_HTTP_PATHS=1`.
  `AMUND_CAPTURE_HTTP_URLS=1` still records the full address, without the query string.

- **`AMUND_SDK_DISABLE_TELEMETRY=1` also stops the list of imported libraries.** `init()` sends the
  names and versions of the AI and database libraries your app imports. Until now only
  `AMUND_DISABLED=1` stopped that, and it turns off the whole SDK.

### Fixed

- **A badly pasted API key no longer crashes your app.** `init()` raised `ValueError` when the key
  had a space or line break inside it. It now logs one warning, without the key, and the SDK stays
  off. The same goes for a key read from `AMUND_API_KEY`. Spaces and line breaks around a key passed
  to `init()` are ignored, as they already were for `AMUND_API_KEY`.
- **LangChain calls are captured again in apps that never build a graph.** When a library loaded only
  part of LangGraph (`langchain-mcp-adapters` imports `langgraph.types`), the LangChain/LangGraph
  adapter never installed and no model call was traced, with no warning. Affects 0.9.1 to 0.12.1.
- **Times such as `14:05:09` are no longer redacted as IPv6 addresses.**
- **Redaction keeps JSON valid.** Redacting a secret inside a JSON string no longer breaks the JSON
  around it, and secrets in escaped JSON are now redacted.

## [0.12.1] — 2026-12-19

### Fixed

- **Async Azure OpenAI calls no longer crash on openai 3.x.** With `AsyncAzureOpenAI`, or `AsyncOpenAI`
  pointed at an Azure host, every call raised `TypeError: object NoneType can't be used in 'await'
expression` inside the app, whether Azure answered or refused. openai 3.x sends through `httpx2`, and
  the SDK attached a sync response hook to its async client. Affects 0.10.0 to 0.12.0.

## [0.12.0] — 2026-12-19

Stable release of the release candidate below, with no code changes. Accepted on dev on 2026-12-19:
installed from the registry, and LangGraph runs landed under their `run()` name with no outcome set.

## [0.12.0rc1] — 2026-12-18

### Added

- **Direct calls to vector stores over HTTP are captured** as retriever spans.
- **Opt-in India PII patterns** (Aadhaar, PAN, UPI) for redaction.

### Changed

- **The name you give `run()` is always the agent.** A LangChain, LangGraph or OpenAI Agents root
  used to take over, and only when it had a usable name, so one workflow could be listed as two
  agents. The framework's own name is now `framework_root` metadata on the root span. If you wrap a
  framework app in `run()`, new runs may appear under your `run()` name instead of the framework's.
  Runs without `run()` are named as before.

### Fixed

- **A batch over the server's size limit is split and resent.** On HTTP 413 the SDK used to drop
  every span in the batch. It now sends each half on its own, halving again if needed, and drops
  only a single span that is too large by itself.
- **Tool arguments in Anthropic replies are sent as JSON.** They were a Python `repr`
  (`{'a': True}`), which nothing downstream could parse.
- **LangChain and other message objects in OpenAI Agents payloads keep their structure** instead of
  being sent as a Python `repr`.
- **A rejected API key is logged once per process**, not on every batch. A malformed key is
  rejected at start-up.
- **Redacting a secret inside JSON keeps the JSON valid.**
- **The compatibility manifest lists only libraries the SDK captures.**
- **Gemini cost accuracy.** A short model id no longer borrows a longer catalog key's price across a
  tier word: `gemini-3.5-flash` was billed at the `gemini-3.5-flash-lite` rate. Reverse (alias)
  matching now only crosses date/version/`-preview`/`-latest` suffixes, and forward matching rejects
  modality variants (`-image`, `-tts`, `-audio`, `-live`, ...) and minor versions (`gpt-5.6` is not
  `gpt-5`). Unmatched models stay unpriced.
- **Gemini cached-input pricing.** `gemini-2.5-pro`, `gemini-2.5-flash` and `gemini-2.5-flash-lite`
  now carry the server catalog's cached-input rates; added `gemini-4-carbon`, `gemini-4-neon` and
  `gemini-4-hydrogen` from Google's published prices. `google-genai` is listed in the compat
  manifest (generate_content traced; the 3.x Interactions API is not yet).
- **SDK boot scripts are no longer reported as agents.** A run named after a boot script
  (`morse_boot`, `amund_boot`, `sdk_boot`) sends its root span as `custom`, not `agent`, and those
  script names are never used as the default agent name.

## [0.11.0] — 2026-12-08

Stable release of the release candidate below, with no code changes. Accepted on dev on
2026-12-08: installed from the registry, a traced run landed, `record_outcome_by_key` was applied
to it after two forced HTTP 502s (same `event_id` on all three attempts), and a 422 was not retried.

## [0.11.0rc2] — 2026-12-08

### Added

- **`record_outcome_by_key()`** reports a business outcome (a refund paid, a ticket closed) against a
  record key such as `order_id`, without needing a trace id. It takes one event or a list, and
  splits a list into requests of at most 100 events. It never raises; it returns `None` on failure.
  It calls `POST /api/v1/outcomes/by-key`.
- **Opt-in W3C process baggage.** `inject_process_baggage(headers)` writes the active run's
  `process_id` and record keys into a `baggage` header (`amund.process_id`,
  `amund.record_key.<type>`). `extract_process_baggage(headers)` reads them on the receiving side
  and links them to the active run, and stamps `amund.process_id`. Amund never adds `baggage` by itself, because it travels to every
  downstream service. Call the helper only on trusted internal hops. Unrelated `baggage` members
  are kept. The constants `W3C_BAGGAGE_HEADER`, `BAGGAGE_PROCESS_ID_KEY` and
  `BAGGAGE_RECORD_KEY_PREFIX` are exported.

### Fixed

- **`record_outcome_by_key()` no longer drops an outcome on one transient error.** Each request now
  retries on HTTP 5xx, 429 (waiting for `Retry-After`, capped at 2 seconds) and network errors.
  There are 3 attempts in all and under 5 seconds of waiting. Other 4xx errors are not retried.
- **Every event now carries an `event_id`.** If you do not pass one, the SDK generates one before
  the first attempt and reuses it on each retry. The server ignores a repeated `event_id`, so a
  retry never writes an outcome twice. An `event_id` you pass is kept as is.
- **Failures are easier to read.** The warning now includes the HTTP status and the first 200
  characters of the response body (for example the API's 422 message). When a later chunk of a
  batch fails, the warning says how many events were already written.

## [0.10.0] — 2026-12-06

**Breaking: every Morse name is now Amund, with no aliases.** 0.10.0 completes the move from Morse to
Amund that 0.9.1 started. The old public names, environment variables and wire names are removed, not
deprecated. To upgrade from 0.9.x: rename the three public classes, rename `MORSE_*` environment
variables to `AMUND_*`, and switch anything that reads the SDK's spans, logs or headers to the new
names in the tables below.

Server compatibility: 0.10.0 needs an Amund API release that accepts the new wire names (`amund.*`
resource keys, `amund_app`, User-Agent `amund-python/<v>`, scope `amund`) and sends the `X-Amund-*`
response headers. That API keeps accepting the old names, so 0.9.x SDKs keep working against it.

### Removed

- **The `morse-ai` compatibility package.** No `morse-ai` 0.10.0 is published. Already-published
  `morse-ai` versions stay on PyPI (pinned to `amund==0.9.1`) and are marked deprecated there.
  `import morse_ai` is gone; use `import amund`.
- **`MORSE_*` environment variable fallbacks.** Only `AMUND_*` names are read. A deployment that sets
  only `MORSE_API_KEY` now runs with the SDK dormant (no key, no auto-init, no error).
- **The `api.morseai.dev` alias host.** `https://api.amundai.com` is the default and only built-in
  host. An explicit `AMUND_ENDPOINT` or `init(endpoint=...)` still sends anywhere you point it, but
  the SDK no longer treats `api.morseai.dev` as its own backend (HTTP auto-capture now traces calls
  to it like any other host).

### Changed — public Python API

| 0.9.x (removed)                                      | 0.10.0                                                  |
| ---------------------------------------------------- | ------------------------------------------------------- |
| `amund.adapters.langchain.MorseCallbackHandler`      | `amund.adapters.langchain.AmundCallbackHandler`         |
| `amund.logging.MorseHandler`                         | `amund.logging.AmundHandler`                            |
| `amund.client.MorseClient`                           | `amund.client.AmundClient`                              |
| `MORSE_<NAME>` environment variables (every setting) | `AMUND_<NAME>` (e.g. `AMUND_API_KEY`, `AMUND_ENDPOINT`) |
| `pip install morse-ai` / `import morse_ai`           | `pip install amund` / `import amund`                    |

`LangGraphCallbackHandler` now subclasses `AmundCallbackHandler`; `isinstance` checks against the old
class name must be updated.

### Changed — wire names (what the SDK sends and reads)

| 0.9.x                                                                  | 0.10.0                                                                     |
| ---------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| JSON trace `resource["morse_ai.source"]`                               | `resource["amund.source"]`                                                 |
| JSON trace `resource["morse_ai.framework"]`                            | `resource["amund.framework"]`                                              |
| JSON trace `metadata.morse_app`                                        | `metadata.amund_app`                                                       |
| HTTP `User-Agent: morse_ai-python/<version>`                           | `User-Agent: amund-python/<version>`                                       |
| OTel instrumentation scope `morse_ai`                                  | `amund`                                                                    |
| Default log `service_name` `morse_ai.sdk`                              | `amund-sdk-python`                                                         |
| Response header read: `X-Morse-Diagnostics`                            | `X-Amund-Diagnostics`                                                      |
| Response headers read: `X-Morse-Quota-Limit` / `-Remaining` / `-Reset` | `X-Amund-Quota-Limit` / `-Remaining` / `-Reset`                            |
| SDK self-diagnostics fingerprints `morse_ai.<module>.<fn>`             | `amund.<module>.<fn>` (e.g. `amund.init`, `amund.adapters.openai.install`) |

The OTLP span and resource attribute keys were already `amund.*` in 0.9.1 (table in the 0.9.1
entry below) and do not change.

### Changed — internal markers (only visible if you inspect patched objects)

| 0.9.x                                                                                                          | 0.10.0                                                                         |
| -------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| Install/patch flags `_morse_ai_installed`, `_morse_ai_wrapped`, `_morse_ai_azure_hook`, `_morse_ai_original_*` | `_amund_installed`, `_amund_wrapped`, `_amund_azure_hook`, `_amund_original_*` |
| `_morse_patched`, `_morse_traced`                                                                              | `_amund_patched`, `_amund_traced`                                              |
| Context variables `morse_ai_*`, `morse_in_db_span`                                                             | `amund_*`, `amund_in_db_span`                                                  |
| Django / Celery signal `dispatch_uid` `morse_ai_db_capture`, `morse_ai_queue_prerun`, `morse_ai_queue_postrun` | `amund_db_capture`, `amund_queue_prerun`, `amund_queue_postrun`                |

## [0.9.1] — 2026-12-05

First stable release as `amund`. Span and resource attributes are now emitted under `amund.*` (see
below); the server reads `amund.*` first and falls back to `morse.*`, so older SDKs keep working.
Anything that reads the SDK's exported spans directly must switch to the new keys. The 0.9.1rc1
release candidate carried the same changes.

### Changed

- **Span and resource attributes are emitted under `amund.*` (Harness² track).** Every OTLP attribute the SDK emitted as `morse.<suffix>` is now emitted as
  `amund.<suffix>` ONLY: no double emission. The server reads `amund.*` first and falls back to
  `morse.*`, so older SDK versions keep working. `amund.harness.*` is unchanged. The instrumentation
  scope name (`morse_ai`) and `morse_ai.framework` / `morse_ai.source` inputs are untouched. Export
  batching is unchanged.

| Old key (`morse.*`)                     | New key (`amund.*`)          |
| --------------------------------------- | ---------------------------- |
| `morse.span_type`                       | `amund.span_type`            |
| `morse.cost_usd`                        | `amund.cost_usd`             |
| `morse.input_data`                      | `amund.input_data`           |
| `morse.output_data`                     | `amund.output_data`          |
| `morse.context_segments`                | `amund.context_segments`     |
| `morse.metadata.<key>`                  | `amund.metadata.<key>`       |
| `morse.agent`                           | `amund.agent`                |
| `morse.agent_version`                   | `amund.agent_version`        |
| `morse.identity_source`                 | `amund.identity_source`      |
| `morse.app`                             | `amund.app`                  |
| `morse.thread_id`                       | `amund.thread_id`            |
| `morse.user_id`                         | `amund.user_id`              |
| `morse.user_metadata`                   | `amund.user_metadata`        |
| `morse.outcome.success`                 | `amund.outcome.success`      |
| `morse.outcome.label`                   | `amund.outcome.label`        |
| `morse.record_key.<type>`               | `amund.record_key.<type>`    |
| `morse.framework`                       | `amund.framework`            |
| `morse.source`                          | `amund.source`               |
| `morse.prompt.name`                     | `amund.prompt.name`          |
| `morse.prompt.version`                  | `amund.prompt.version`       |
| `morse.prompt.link_source`              | `amund.prompt.link_source`   |
| `morse.exception_type`                  | `amund.exception_type`       |
| `morse.error_message`                   | `amund.error_message`        |
| `morse.sdk.version` (resource)          | `amund.sdk.version`          |
| `morse.process.service_name` (resource) | `amund.process.service_name` |

### Added

- **Harness telemetry v1 (H2-C5; Harness² track, released in 0.9.1).** Optional
  `harness_hash`, `harness_version`, `harness_channels_changed`, `harness_channels_incomplete`,
  `harness_parent_hash` and `harness_run_role` keyword arguments on `amund.init()` (default for every
  trace) and `amund.run()` (overrides per field). They are validated locally and never raise: an invalid
  value is dropped with one debug log line; unknown items in `harness_channels_changed` are dropped
  individually, duplicates collapse and `harness_channels_incomplete` is set; fields that need a hash are
  dropped without a valid `harness_hash`. They ride the root span as `amund.harness.hash`, `.version`,
  `.channels_changed` (string array), `.channels_incomplete`, `.parent_hash` and `.run_role`, and as the
  same snake_case names on the JSON trace payload. Omitted fields add nothing. New
  `amund.compute_harness_hash(paths, root=None)` returns the `file_set_hash` of files and directories
  (raw bytes, root-relative NFC forward-slash paths, sorted by UTF-8 bytes). Contract:
  `harness-telemetry-v1.schema.json`, vendored in `tests/fixtures/harness2/`.

### Fixed

- **A rejected key is named again on OpenTelemetry 1.45+** (MHQ-1922). With
  `opentelemetry-exporter-otlp-proto-http` 1.45, a 401/403 from the OTLP endpoint was reported as
  `dropped N span (send_failed) — could not reach the Amund API`, because the SDK read the HTTP
  status from the exporter's private `_export()`, which 1.45 no longer calls. The status is now
  read from the `requests` session the SDK hands the exporter, which every supported version
  (1.27 and later) sends through. A rejected key prints `Amund rejected the API key (401)…` on
  1.44 and 1.45; a refused connection still says "could not reach the Amund API". On the oldest
  supported exporters (1.27), where a refused connection escaped `export()` and the batch was
  lost uncounted, the drop is now counted and reported too.
- **A tool wrapped in `span(name, "tool")` is no longer recorded twice under `wrap()`**
  (MHQ-1928). The OpenAI and Google GenAI raw-client adapters infer a `tool` span for every
  tool call they see answered. When the app also opens its own tool span for that call, the
  manual span now stands in for the inferred one and gains the `tool_call_id`. It matches on
  the tool's name (a span that started after the model asked for the call), or on
  `tool_call_id` metadata when the span has another name. Tools without a manual span are
  still inferred.
- **init() no longer raises without a key** (MHQ-1922). A missing `AMUND_API_KEY` (and
  `MORSE_API_KEY`), or an empty or non-string `api_key=` argument, logs one warning on the
  `amund` logger (`amund: no API key (set AMUND_API_KEY); tracing is off`) and the SDK stays a
  no-op, the same as `AMUND_DISABLED=1` and the TypeScript SDK. A deploy without the variable
  no longer crashes at startup.
- **A rejected key no longer reads like a network fault** (MHQ-1922). When export gets 401/403
  (OTLP exporter and legacy batch transport), the SDK prints `amund: Amund rejected the API key
(401): N span(s) dropped. Check AMUND_API_KEY (or MORSE_API_KEY) or get a new key in
Settings → API keys.`, matching the TypeScript SDK. Network failures keep the "could not
  reach the Amund API" wording.
- **Failed model calls say why** (MHQ-1921). A failed `llm` span from the OpenAI, Anthropic or
  Google GenAI adapter carries the provider's HTTP status and error text as metadata
  (`http.status_code`, `provider_error`, and Google's `provider_error_status`), so a 404 for an
  invalid model is no longer read as another failure.
- **The root error message names the exception type** (MHQ-1921), e.g.
  `NotFoundError: The model `gpt-9` does not exist`, for `trace_agent` and `run()`.
- **Inferred tool spans end before the next model call starts** (MHQ-1921, MHQ-1410). The
  OpenAI and Google GenAI adapters start the next `llm` span after closing the tool spans its
  request answers, so the timeline no longer shows a tool overlapping the call that waited on it.
- A plain-Python tool wrapped in `span(name, "tool")` that raises already left a failed `tool`
  span with the exception type; this is now covered by a test (MHQ-1921).

## [0.9.1rc1] — 2026-11-25

### Changed — the package is now `amund` (`morse-ai` becomes a compatibility shim)

Morse is now Amund. **BREAKING for packaging only; existing code keeps running.**

- The distribution is `amund` (`pip install amund`) and the import package is `amund`
  (`import amund`, `from amund.adapters.openai import ...`). Extras are unchanged
  (`amund[anthropic]`, `amund[all]`, ...). The version line continues from `morse-ai`.
- `morse-ai` is still published from this repo, at the same version, as a compatibility shim:
  its wheel contains only a `morse_ai` package and depends on `amund==<same version>` (every
  extra is mirrored, e.g. `morse-ai[anthropic]` pulls `amund[anthropic]`). `import morse_ai`
  returns the `amund` module itself, and an import hook maps every `morse_ai.<sub>` to the
  already-loaded `amund.<sub>` module, so `isinstance` checks, singletons and
  `mock.patch("morse_ai....")` targets keep working. Importing it emits one `DeprecationWarning`
  pointing to `pip install amund` / `import amund`. `pip uninstall morse-ai` leaves `amund` working.
- Environment variables are now `AMUND_*` (`AMUND_API_KEY`, `AMUND_ENDPOINT`, `AMUND_DISABLED`,
  `AMUND_CAPTURE_*`, ...). Every `MORSE_*` name is still read as a fallback. When both are set to
  non-empty values, `AMUND_*` wins (a debug log on the `amund._internal` logger notes the conflict
  once per name, without the values). All reads go through `amund._internal.env.get()`.
- The SDK's logger is now `amund` (`amund._internal` for diagnostics), was `morse_ai`. If you set
  its level or handlers by name, rename it. SDK log lines are prefixed `amund:`.
- Product name in messages and docs is Amund; package URLs point to https://amundai.com,
  https://docs.amundai.com and https://github.com/MorseAI-HQ/amund-sdk-python.
- **Unchanged on the wire (at the time of this release; `morse.*` moved to `amund.*` later, see Unreleased):** span and resource attribute keys (`morse.*`, `morse_ai.framework`,
  `morse_ai.source`), the OTel instrumentation scope name (`morse_ai`), diagnostics fingerprints,
  `X-Morse-*` headers, the `morse_ai-python/<version>` User-Agent, the `morse_ai.sdk` default log
  service name, and the default endpoint (see below). Dashboards, alerts and server-side parsing see
  no difference.

### Changed — default endpoint moves to api.amundai.com

- Default endpoint is now https://api.amundai.com/api/v1/traces/batch. https://api.morseai.dev
  remains a supported alias for the same service; a `MORSE_ENDPOINT` pinned to it keeps working.
- HTTP auto-capture now recognises both production API hosts (`api.amundai.com`,
  `api.morseai.dev`) as the SDK's own backend and never records calls to them as `http` spans,
  even when `MORSE_ENDPOINT` is unset.
- `api.morsehq.dev` is no longer a production host. A `MORSE_ENDPOINT` pointing at it is still
  used as given, but traces sent there no longer reach production; switch to the default.

### Fixed — LangChain messages are recorded as JSON, not Python repr (MHQ-1936)

- Message objects captured from LangChain (`HumanMessage`, `AIMessage`, ...) are serialized as
  `{type, content, ...}` JSON instead of their Python `repr`, so the trace view shows readable
  inputs and outputs.

### Fixed — `claude_agent_sdk` no longer reports the CLI exit status as an outcome (MHQ-1914)

The adapter used to call `set_outcome(success=not is_error)` from the final `ResultMessage`.
`is_error` is how the CLI turn ended, not whether the task worked, and a developer-tier outcome
outranked later business records. The adapter now records only aggregate cost from the
`ResultMessage`; set outcomes with `set_outcome()` or a connected business source.

### Added — request details on `http` spans (MHQ-1892)

- `http` spans from the httpx and requests auto-capture now carry `http.request.method`, `url.path`
  (path only, never the query string; `MORSE_CAPTURE_HTTP_PATHS=false` turns it off) and, when the call sets one, `http.request.timeout` in seconds
  (the read timeout for a `(connect, read)` tuple). They are set before the call, so a failed or
  timed-out call keeps them. The failure class is still recorded as `exception.type`.
- `url.full` (scheme, host, port and path, query string and credentials removed) is recorded only when
  `MORSE_CAPTURE_HTTP_URLS` is truthy. Off by default. Headers and bodies are never recorded.
- The span name stays `METHOD host`, so grouping and pricing keys do not change.

## [0.9.0] — 2026-11-19

### Added — `traceparent` on model calls so a gateway joins the trace (MHQ-1880)

- Anthropic (`messages.create`, `create(stream=True)`, `messages.stream`, sync and async, plus
  `beta.messages.create` under the zero-code patch) and OpenAI (`chat.completions.create`,
  `responses.create`, sync, async, stream) calls made inside an active trace now send one extra
  HTTP request header: `traceparent: 00-<trace id, 32 hex>-<span id, 16 hex>-<01|00>`. The span id
  is the call's `llm` span, and the exported OTLP span now uses that same id, so a gateway
  (LiteLLM) that forwards the header produces a span that is a child of it and the server merges the
  two records of one call. Inside a LangChain/LangGraph `llm` span the header names that span.
- Nothing else is sent. No header goes out with no active trace, and a `traceparent` you set in
  `extra_headers` is never replaced (your dict is copied, not changed).
- Opt out: `MORSE_PROPAGATE_TRACE_CONTEXT=false` (or `0`), `morse_ai.init(propagate_trace_context=False)`,
  or `wrap(client, propagate_trace_context=False)`.
- Exported span ids are now the first 64 bits of Morse's span id instead of random ones.

### Fixed — the provider's response id is recorded on Anthropic and LangChain `llm` spans (MHQ-1880)

- Anthropic calls (including `create(stream=True)`) and LangChain/LangGraph calls now record
  `metadata.response_id` (`msg_…`, `chatcmpl-…`), as the OpenAI and Google Gen AI adapters already
  did. The server uses it to merge a gateway's record of the same call when the two arrive in
  separate traces. LangChain does not expose the id for streamed calls; `traceparent` covers those.

## [0.8.1] — 2026-11-15

### Changed — default endpoint moves to morseai.dev

- Default endpoint is now https://api.morseai.dev. https://api.morsehq.dev remains supported; set MORSE_ENDPOINT to keep it.
- Docs links, project URLs and contact addresses now point at morseai.dev.

### Changed — no API key: a loud one-time warning at exit (MHQ-1787)

- With no `MORSE_API_KEY` and no `init()`, `morse_ai.run()` and `@trace_agent` still return a
  trace id but send nothing. The process now also logs one warning at exit, `morse_ai: N run(s) not
sent: no API key (set MORSE_API_KEY or call init())`. No public API change; `MORSE_DISABLED=1`
  stays silent.

### Docs — Python 3.11 or newer is stated at the top of the README (MHQ-1788)

### Fixed — Strands traces report the Morse SDK version (MHQ-1740)

- Spans exported through the SDK's OTel provider now carry the `morse.sdk.version` resource
  attribute. Framework spans with no Morse scope (Strands) previously showed `sdk_version`
  `otlp/http` in Morse.

### Fixed — Azure OpenAI spans are priced on the canonical model (MHQ-1741)

- **Azure Responses API calls were unpriced.** Azure echoes the _deployment name_ as
  `response.model` on the Responses API (measured 2026-11-04 on api-version
  `2025-04-01-preview` and on `/openai/v1`, streamed and not), so an `AsyncAzureOpenAI`
  `responses.create(model="morse-hr-mini")` span recorded `model="morse-hr-mini"` and cost $0.
  Every Azure response, on both APIs, carries the canonical dated model in the
  `x-ms-served-model` header (`gpt-4.1-mini-2025-04-14`); the adapter now reads it and uses it
  as the span model and for pricing.
- **The deployment is no longer lost on Chat Completions.** Azure spans now carry
  `metadata.provider = "azure_openai"`, `metadata.azure_deployment` and
  `metadata.azure_model_source` (`served_model_header`, `response` or `deployment` — the last
  only when neither the header nor a differing body model is available, i.e. the old behaviour).
- Covers `chat.completions.create` and `responses.create`, sync, async and streaming,
  `with_raw_response` (LiteLLM's Azure path), `wrap()` and the zero-code `install()`.
  Detection: `AzureOpenAI` / `AsyncAzureOpenAI`, or any OpenAI client whose `base_url` is an
  Azure OpenAI host (`*.openai.azure.com`, `*.cognitiveservices.azure.com`,
  `*.services.ai.azure.com`). The header is read by a response hook appended (once) to the
  Azure client's own httpx client; the customer's hooks keep running and the returned objects
  are unchanged. Non-Azure clients are untouched.

## [0.8.0] — 2026-11-04

Everything below shipped first as `0.8.0rc1` (2026-11-04) and was acceptance-tested on the
testbed apps against Morse dev before this release (SDK_PUBLISHING.md §1.1).

### Added — zero-code AWS Strands Agents tracing (MHQ-133)

- **`strands` joins the auto-detect map.** With `MORSE_API_KEY` + `init()`, the spans Strands
  Agents emits through its own OpenTelemetry tracer (`invoke_agent`, `execute_event_loop_cycle`,
  `chat`, `execute_tool`, `invoke_swarm` / `invoke_graph`) are exported to Morse's OTLP endpoint,
  where the GenAI conventions are mapped to agent / llm / tool spans and priced server-side
  (Bedrock ids such as `us.amazon.nova-micro-v1:0` included). New optional extra:
  `morse-ai[strands]` (`strands-agents>=1.0.0`).
- **Nothing global changes.** When the app has no OTel SDK provider, Strands' spans are started on
  the Morse SDK's own provider (same sampling, redaction and delivery as `run()` traces). When the
  app configured its own provider (`StrandsTelemetry()`, another backend), its exporters keep
  receiving the spans unchanged and a copy of the Strands-scope spans is forwarded to Morse.
- **No double counting:** while Strands invokes a model it marks itself the LLM owner, so the
  zero-code OpenAI and Anthropic patches skip the same call (Strands' `OpenAIModel`,
  `AnthropicModel`, LiteLLM). The Anthropic patch now honours the LLM owner too.
- **Multi-agent spans are typed `agent`** (`morse.span_type`); the server otherwise types any span
  with a `gen_ai.*` attribute as `llm`.
- **Span-event attributes are redacted** in the export path, like span attributes. Strands puts
  prompts and completions in events by default.
- Known limits: a Strands trace is separate from an open `morse_ai.run()` trace; the server does
  not yet label these traces with a framework or an SDK version.

### Added — zero-code google-genai tracing (MHQ-1506)

- **`google-genai` joins the auto-detect map.** With `MORSE_API_KEY` + `init()`,
  `client.models.generate_content`, `generate_content_stream` and the async
  `client.aio.models` variants are traced for the Gemini API and Vertex AI
  (`vertexai=True`). New optional extra: `morse-ai[google_genai]` (`google-genai>=1.0.0`).
- **One `llm` span per billed request.** The adapter patches the SDK's per-request
  methods, so automatic function calling and continuation round trips each get their own
  span and cost (the public call only returns the last request's usage). Outside an open
  `run()`, one `generate_content` call (AFC loop included) is one trace; each streamed hop
  records its own.
- **Tokens and cost:** input = `prompt_token_count` + `tool_use_prompt_token_count`;
  output = `candidates_token_count` + `thoughts_token_count` (thinking is billed as
  output), also sent as `reasoning_tokens`; `cached_content_token_count` is sent as
  `cached_input_tokens` and priced at the cached rate. `metadata.provider` is `gemini`
  or `vertex_ai`, with `metadata.location` on Vertex.
- **Streams** record one span when the stream ends, with the final usage, the joined
  text and `metadata.time_to_first_chunk_ms`. **Failed calls** record a failed `llm`
  span. **Function calls** become inferred `tool` spans (manual loops and AFC).
- Calls a framework adapter already records (an LLM owner, or an open framework `llm`
  span such as LangChain under `MorseCallbackHandler`) are not recorded twice. Google ADK
  has no Morse adapter, so its model calls are recorded by this one.

## [0.7.0] — 2026-11-03

Everything below shipped first as `0.7.0rc1` (2026-10-24) and was soaked on the testbed apps
against Morse dev before this release (SDK_PUBLISHING.md §1.1).

### Fixed — client-side redaction matches the server (WP-12)

- **Provider keys the server already redacts are now redacted in the process too.** The default
  `api_key_prefixed` pattern gains GitHub fine-grained tokens (`github_pat_`), Stripe restricted
  keys (`rk_live_` / `rk_test_`), Stripe webhook secrets (`whsec_`) and Resend keys
  (`re_<id>_<secret>`, which must contain a digit and an uppercase letter so snake_case identifiers
  such as `re_compile_pattern_cache` are left alone). `sk-ant-` and `sk-proj-` keys were already
  covered by `sk-`.
- **The pattern is now case-sensitive, like the server's.** Before, the whole catalogue was
  compiled case-insensitively, so `SK-...` was redacted here but not on the server.
- **Deeply nested payloads fail closed.** The walk limit rises from 10 to 64 (the ingest limit),
  and a node nested deeper is replaced with `[REDACTED:depth]` instead of being sent unredacted.
- No public API change. A shared table of sample strings
  (`apps/sdk/shared-fixtures/redaction_provider_keys.json`) is asserted byte-for-byte by the server,
  this SDK and the TypeScript SDK.

### Fixed — launch verification (2026-10-24)

- **A failed Anthropic `messages.create` keeps an `llm` span** (MHQ-1415): status `failed`, the
  requested model, latency and the error; no usage, so it is never priced. It previously left no
  span at all.
- **LangChain-Anthropic under `init()` + `MorseCallbackHandler` records one span per call**
  (MHQ-1415). The zero-code Anthropic patch no longer records a second
  `anthropic.messages.create` span when the call runs inside an open framework `llm` span.
- **LangChain prompt-cache writes are reported** (MHQ-1414): `input_token_details.cache_creation`
  is sent as `cache_write_tokens`, so cache writes are no longer priced at the plain input rate.
- **A guardrail cancelled by a sibling's tripwire is not a failure** (MHQ-1406): it completes with
  `metadata.cancelled = true` instead of a `CancelledError` failure.
- **Redaction leaves identifiers alone** (MHQ-1412): the phone, card and SSN patterns no longer
  match digit runs inside UUIDs and hex ids (span ids, retriever document ids). API keys, JWTs,
  secrets and emails are still redacted wherever they appear. The server and TS SDK apply the
  same rule.

### Fixed — WP-3 Python SDK correctness (2026-10-24)

- **Zero-code setup traces raw OpenAI clients** (MHQ-1506, MHQ-1410): `openai` joins the
  auto-detect map, so `MORSE_API_KEY` + `init()` now traces `chat.completions.create` and
  `responses.create`, including through LiteLLM's OpenAI provider (`with_raw_response`) and Agno.
  It previously recorded nothing for these apps. The adapter skips calls a framework adapter
  already records (OpenAI Agents runs, LangChain `ChatOpenAI` under the callback handler).
  `google-genai` and LiteLLM's non-OpenAI providers are still not covered.
- **LangGraph's zero-code install no longer races the import** (MHQ-1537). `langgraph` is a
  namespace package the import hook could not wrap, so a background thread installed the adapter
  while the app was still importing, which could deadlock on a `langchain_core` module lock
  (`_DeadlockError`, LangGraph spans silently lost). The adapter now installs at the end of
  `langgraph.pregel`'s import, in the importing thread.
- **OpenAI streaming is traced** (MHQ-1407): `stream=True` on Chat Completions and Responses
  (sync, async, `next()`-style consumers, `.stream()` helpers, `with_raw_response`) records model,
  tokens, cost and output when the stream ends, instead of a span with all of them NULL and a $0
  trace. Without `stream_options={"include_usage": True}` the span has no tokens and says so
  (`metadata.usage_unavailable`).
- **Raw OpenAI: failed calls and tools** (MHQ-1410): a call that raises records a failed `llm`
  span (model, latency, error, exception type); tool calls become `tool` spans inferred from the
  response that requested them and the request carrying their result (`transfer_to_*` calls carry
  `metadata.handoff_target`); the input panel keeps assistant tool calls, tool results and the
  Responses API's `function_call` / `function_call_output` items.
- **`track()` / `batch_track()` store runs** (MHQ-1410): they sent a payload the server rejected
  with 422, which the SDK swallowed. They now build the same trace as `record()`; unknown keys go
  to `metadata`, and a `batch_track()` run without `agent` is skipped.
- **LangChain tool-calling turns have output** (MHQ-1410): the `llm` span lists the requested tool
  calls instead of `{"text": ""}`.
- **Cached tokens are reported** (MHQ-1236): OpenAI spans now carry `cached_input_tokens` (computed
  for pricing but never sent). OpenAI, Anthropic and Claude Agent SDK spans send `0` rather than
  NULL when usage is reported with no cache activity.
- **Bundled pricing has the WP-8 catalog rows** (2026-10-24): 50 models added to match the server
  catalog (OpenAI gpt-5.1 to gpt-6.x, gpt-5-pro, o3-pro, o1-pro; Gemini 3.x/4; Bedrock Nova, Llama,
  Mistral, gpt-oss; Claude Mythos 5/5.1). SDK-side estimates for these fell back to a cheaper
  prefix (`gpt-5-pro` priced as `gpt-5`) or to no price at all.
- **`set_prompt` reads string versions** (MHQ-1415): `"3"` / `"v3"` are recorded as version 3
  instead of being dropped silently; any other non-integer version is dropped with a one-time
  warning.
- **DB capture keeps psycopg 3 connections real** (MHQ-1357): `psycopg.connect()` returns the real
  `psycopg.Connection` (traced through its `cursor_factory`) instead of a proxy, so LangGraph's
  `PostgresSaver` no longer rejects it with "Invalid connection type" when capture is on.

### Fixed — Anthropic streaming is traced (MHQ-1415)

- **`messages.stream()` now records an `llm` span**, sync and async, under both zero-code
  instrumentation and `wrap()`. It previously recorded nothing: `stream()` sends its own request
  and never calls `create()`. The span is written when the `with` block ends, from the SDK's own
  accumulated message, so model, tokens, cache tokens, cost and output are all present.
- **`messages.create(stream=True)` records model, tokens and cost.** Usage is rebuilt from the
  `message_start` and `message_delta` events instead of producing a span with all of them empty.
- Streamed spans carry `metadata.streamed = true`. A stream the caller stops reading early is kept
  and marked `metadata.stream_incomplete = true` (output tokens are partial); an exception inside
  the stream records the span as `failed` with the error.

### Changed — behaviour change, default-on (agent-identity-v2, MHQ-1408)

Set `MORSE_AGENT_IDENTITY=legacy` to restore the previous naming and span shape.

- **One real agent per app.** The root agent is named in this order: `run("name")`, the framework's
  own root (LangGraph graph name, OpenAI Agents starting agent), `OTEL_SERVICE_NAME`, then the entry
  script. A name that came from the entry script is sent with `identity_source=entry_script` so the
  Agents page can ask you to name it.
- **`run("name")` no longer forks a second agent.** Around a framework app, the discovered root keeps
  the agent identity and the run name is sent as the `morse.app` label.
- **LangChain/LangGraph internals are spans, not agents.** Chains, prompt/parser wrappers and
  `__start__`/`tools`/`agent` nodes are `custom` spans (`metadata.node_kind` = `chain`/`node`). A
  graph node that makes an LLM call (an analyst, a supervisor) is still an agent.
- **Correct parents.** LangChain spans parent from the callback run tree, so parallel branches no
  longer nest under each other and LLM/tool spans no longer land on the root placeholder. Spans
  leave the shared stack by identity, not `pop()`.
- **OpenAI Agents:** a handoff target is a sub-agent of the agent that handed off to it.

### Added

- **`get_prompt(name, *, label=None, version=None, if_none_match=None, cache_ttl=None)`** fetches a hosted prompt
  from the registry (`GET /api/v1/prompts/{name}`, needs a key with the `prompts:read` scope).
  Returns `Prompt(name, version, template_text, labels, etag, not_modified)`; a 304 gives
  `not_modified=True` with the etag. Typed errors `PromptAccessError`, `PromptNotFoundError`,
  `PromptRateLimitError` (`.retry_after`), all subclassing `PromptError`. Deliberately thin: no
  retries, no fallback.
- **Optional prompt cache.** `get_prompt(..., cache_ttl=seconds)` serves a process-local LRU
  (default 256 entries, thread-safe); stale entries revalidate with `If-None-Match` and errors are
  never masked by stale data. Off by default (`None`/`0`): no cache read or write. Passing your own
  `if_none_match` bypasses it. New `configure_prompt_cache(max_entries=256)` and
  `clear_prompt_cache()`. We recommend caching in some form: call the API directly, use your own
  cache, or use `cache_ttl`.
- **OpenAI Responses thread facts.** `responses.create` LLM spans now carry `response_id`,
  `previous_response_id` and `conversation_id` (a string, or the `id` of a conversation object) in
  span metadata, only for the keys present. Streamed calls get `previous_response_id` and
  `conversation_id` only, since no final response object is available to the adapter.
  No new public function.
- **`init(capture_end_user=False)`: opt-in end-user capture.** When `True`, the OpenAI adapter
  reads `user` / `safety_identifier` and the Anthropic adapter reads `metadata.user_id`, and sets
  the trace `user_id` to `"h:" + sha256(value)[:32]`. The raw value is never sent, a `user_id` the
  app already set wins, and `customer_id` is never set. Off by default: behaviour is unchanged.

- **`get_prompt(..., link=True)` links the open run to the fetched prompt version** (UP-09). With a
  run open at call time, the fetched `(name, version)` is recorded with `link_source="fetch"` (JSON
  `prompts[].link_source`; OTLP `morse.prompt.link_source`), on the open span if any. Cache hits link;
  a 304 links via the SDK's own cached copy (none cached: no link); no open run: no-op; never raises.
  Opt out with `link=False`. A `set_prompt` for the same name, version and span is deduped into one
  reference marked `fetch`. One info log line per process on the first link.

### Changed — behaviour change, no API change

- **Database and HTTP capture are now ON by default.** Inside an open trace, queries from
  `sqlite3`, `psycopg2`, `psycopg` and Django, and calls from `httpx` and `requests`, are recorded
  as `db` / `http` child spans without any setup. Nothing is recorded when no trace is open.
  Before 0.7.0 this needed `MORSE_CAPTURE_DB=1`.
  **To opt out and keep the old behaviour, set `MORSE_CAPTURE_INFRA=0`** (or
  `MORSE_CAPTURE_DB=0` / `MORSE_CAPTURE_HTTP=0` individually; a specific flag wins).
  Expect a higher span count per trace.
- What is recorded is unchanged and unchanged in spirit: SQL statement text (never bound
  parameters), `METHOD host` for HTTP (never path, query, headers or bodies). LLM provider hosts
  and the Morse ingest host stay excluded.
- **Literal values written inline in SQL are now replaced with `?`** (strings, numbers, hex,
  dollar-quoted bodies, comments) before the statement is stored.
- **A failed db / http / queue span records the error class, not the message.** Driver and URL
  messages carry row values, request paths and broker credentials.
- **Per-trace caps:** at most 200 `db`, 100 `http` and 100 queue publish spans per trace; the rest
  fold into one summary span per kind (`infra.suppressed_count`).
- **Infra spans never fail a trace, and queue spans are not billable** (MHQ-1404). A failed
  `db`, `http` or `queue` span stays failed on its own row, but the server no longer marks the
  whole trace failed because of it. Queue publish spans now carry the new `queue` span type
  (was `custom`) and join `db`/`http` as non-billable (ADR-033 D1). Needs a server that knows the
  `queue` type; older servers reject it.

### Added

- **Queue spans.** Celery and SQS (`boto3`) publishes inside a trace record a `queue` span
  `publish <destination>` with OpenTelemetry messaging attributes, and inject a W3C `traceparent`
  into the message headers / message attributes. On by default; `MORSE_CAPTURE_QUEUE=0` disables.
- **Consumer-side trace continuation, opt-in** (`MORSE_CAPTURE_QUEUE_CONSUMER=1`): Celery workers
  join the producer's trace automatically; for SQS use
  `morse_ai.queue_capture.continue_from_sqs_message(msg, queue_url=...)`. A missing or malformed
  `traceparent` starts a fresh trace.
- `benchmarks/infra_capture_overhead.py` — measures no-trace overhead and per-span cost against
  fixed thresholds.

### Added — attribution capture (MHQ-1275)

All additive; old servers ignore the new fields and old SDKs send none.

- **`morse_ai.link_record(key_type, key_value)`** and
  **`run(..., record_keys={...})`** link a trace to business-record ids (a ticket,
  an order) so later outcomes can be matched to it. Keys accumulate; invalid
  ones are dropped with a debug log; max 20 per trace. Use opaque ids, not
  personal data.
- **`init(..., agent_version=)`** and **`run(..., agent_version=)`**: a declared
  version label (max 128 chars); the per-run value overrides the init default.
- **`morse_ai.set_prompt(name, version=None)`** records a prompt reference on the
  current trace, pinned to the open span when called inside one (max 20 per
  trace). OTLP carries one reference per span (last one wins on that span); the
  JSON path carries all.
- **Git revision detection** now also honours `MORSE_GIT_REVISION` (highest
  priority, for Docker builds with no `.git`) and `SOURCE_VERSION`.
- **`service.version`** is read from `OTEL_RESOURCE_ATTRIBUTES` and sent as a
  resource attribute on both the OTLP and JSON paths. No new `init()` parameter.
- Wire: trace fields `record_keys`, `agent_version`, `prompts`; OTLP root-span
  attributes `morse.record_key.<type>`, `morse.agent_version`; span attributes
  `morse.prompt.name` / `morse.prompt.version`.

### Fixed

- **OpenAI Agents adapter records failures and the served model** (MHQ-1406). A model-call
  exception under a bare `Runner.run/run_sync/run_streamed` now fails the trace (with
  `error_message` and `exception_type`) instead of storing it `completed`; a function tool that
  raises (which the Agents SDK swallows and feeds back to the model) now shows a `failed` tool
  span; and an `Agent` with no `model=` resolves `RunConfig.model` / the SDK default so the LLM
  span carries a model name and gets priced.

- **claude-agent-sdk adapter: tool error detail and sub-agent nesting (MHQ-1416).** A failed tool span now carries the tool's error text as `error_message` (first 500 chars) and a `<Tool>ToolError` exception type, one span per call (the CLI fires both `PostToolUseFailure` and `PostToolUse`). A sub-agent's tool and LLM spans now nest under its named agent span instead of the root, and spans are sent parents-first so the ingest no longer rewrites a forward-referenced parent to the root.

- **OpenAI Responses API calls are now traced** (MHQ-1198). `wrap()` and
  `install()` instrument `client.responses.create` for synchronous and asynchronous
  clients, alongside Chat Completions. Non-streaming Responses calls record model
  and token usage, with input/output capture and context segments. `install()` skips the Responses
  patch when the installed OpenAI package does not expose the resource classes.
- Untraced `httpx` / `requests` calls no longer parse the request URL just to find out there is
  no trace to attach to.
- **LangGraph adapter: async graphs, duplicate LLM spans, control flow** (MHQ-1402, MHQ-1403,
  MHQ-1405). `asyncio.run(graph.ainvoke(...))` without `morse_ai.run()` now records the same
  llm/tool/node spans, tokens and cost as the sync path (it stored only two spans: LangChain ran
  the handler in a copied context, so the auto-trace was invisible to later callbacks). Each real
  LLM/chain/tool call is recorded once however the handler was attached (auto-install plus an
  explicit `callbacks=[...]`, two instances, inherited child managers), so tokens and cost are no
  longer doubled or tripled. `ParentCommand`, `GraphInterrupt`, `NodeInterrupt` and other
  `GraphBubbleUp` control-flow exceptions no longer mark spans or traces failed.

- **LangChain/LCEL spans keep their nesting** (MHQ-1412). Spans reach the OTLP exporter in
  completion order (child before parent), and the replay only parented a span on parents it had
  already emitted, so prompt/LLM/parser spans under a chain were stored under the trace-root
  placeholder (`0000…0001`). Parents are now emitted before their children. Affects every adapter
  that nests spans, not only LangChain. Also: `framework` is now set from LLM/tool/retriever
  callbacks, not only `on_chain_start`.

### Added

- **Retriever `documents[]` (@beta).** The LangChain and LangGraph adapters now
  report each returned chunk as `{rank, id, content, score, source}` (content
  truncated to 2KB with `truncated: true`, max 10 chunks) so Morse can sample and
  judge retrieval quality. Additive: `docs_count`, `top_score`, `sources`,
  `content_preview` and the LangGraph `metadata` key are unchanged.

### Added

- Failed spans now send the raised exception's class name as `exception_type`, and the OTel
  exporter emits a `recordException`-shaped `exception` event (`exception.type`,
  `exception.message`) so repeated failures can be grouped by type and message.
  Additive; no behaviour change when nothing throws.

## [0.6.0] — 2026-10-01

### Changed — BREAKING

- **Wire attributes moved from `av.*` to `morse.*`** (#1002). Every OTLP
  attribute the SDK emits now uses the `morse.*` namespace. A collector or
  dashboard keyed on `av.*` attributes must be updated.
- **A clean exit no longer claims success** (MHQ-1157). `run()` and
  `@trace_agent` used to send `success=true` when your code returned without error. The server stores
  any `success` as a developer-declared outcome — the top provenance tier,
  which no later eval, classifier or webhook signal could ever overwrite. Now
  only a declared outcome is sent; a raise/throw still records `success=false`.
  Declare outcomes with `morse_ai.set_outcome(success, outcome=None)`.

### Added

- **`morse_ai.set_outcome(success, outcome=None)`** — declares the outcome of
  whichever trace is open, inside `@trace_agent` as well as `run()`, without
  needing the run handle.

### Fixed

- **`sdk_version` is now recorded on OTLP traces.** The instrumentation scope
  carried no version, so every trace was stored as `otlp/http`.
- **OpenAI Agents spans were dropped when `morse_ai.init()` ran before
  `import agents`** (MHQ-1154). The lazy adapter hook patched `Runner` from a
  background thread after the import had returned, so a run started straight
  away raced it and stored only the outer agent span. Adapters now install
  inside the import itself (also covers anthropic, langgraph and
  claude_agent_sdk lazy installs).

- **`claude_agent_sdk.query()` now emits telemetry** (MHQ-1053). The adapter
  wrapped the module-level `query()` only to capture the prompt, so a public,
  documented entry point produced no trace and no `llm` span — while
  `install()` still logged `adapter installed`. You got an encouraging log line
  and silence. `ClaudeSDKClient` was unaffected and stays unchanged.

- **A rate-limited batch is retried instead of dropped** (MHQ-673). The OTLP
  exporter treats only 408 and 5xx as retryable and ignores `Retry-After`, so a
  429 discarded the batch on its first response. The SDK now waits out the
  server's `Retry-After` and redelivers, bounded at 3 retries / 30s. If you are
  over your ingest limit you lose throughput, not data. `Retry-After: 0` — a
  server saying "retry now" — is treated as such rather than as an exhausted
  budget; it briefly ended the retry loop instead of starting it, and never
  shipped in a release.

  `quota_rejected` in your delivery counters therefore means something stricter
  than before: you were rate-limited for long enough that redelivery could not
  catch up, not that one 429 arrived.

- **Spans are no longer attached to a trace that has already been sent**
  (MHQ-980). A finalized trace can survive in the context after its run ends,
  and every reader treated it as live; spans appended to it were silently
  discarded. This was found once in the `openai-agents` adapter (MHQ-672, 28 of
  33 conversations lost) and fixed there alone — the other 50 read sites are now
  fixed too. When it happens, the SDK logs a warning once per process instead of
  saying nothing.

- **Delivery-loss counters survive a process that just exits** (MHQ-1054). The
  diagnostics sender flushes every 5 seconds, so any script, CLI, serverless
  invocation or short-lived task that finished inside that window died with its
  buffer unsent — including runs that lost telemetry and had something to
  report. Draining now happens at interpreter exit, not only when an
  application calls `morse_ai.shutdown()` explicitly.

  A healthy process is unaffected and still transmits nothing at exit, and
  `MORSE_SDK_DISABLE_TELEMETRY=1` still wins.

## [0.5.0] — 2026-08-08

### Changed — BREAKING

- **Sentry is gone from the SDK, replaced by Morse-owned self-diagnostics**
  (MHQ-908). When the SDK absorbs one of its own internal errors it now reports
  to Morse's `/api/v1/diagnostics/sdk` instead of to a third party you may not
  have installed.

  The old reporter **hijacked your global Sentry client** (MHQ-729) — if you
  used Sentry, the SDK could reconfigure it underneath you. That is the defect
  this removes. If you were relying on Morse SDK errors reaching your Sentry,
  they no longer will; they reach your own `morse_ai` logger instead.

  **This is on by default, at level `error`.** Upgrading turns transmission on.
  Two channels, both silent on a healthy install: absorbed **errors** carrying
  a Morse-scoped stack (our frames only — yours collapse to a count, and frame
  locals are never read), and aggregate **delivery counters** telling you when
  telemetry is being dropped.

  Everything transmitted is also written to your own logger first, rate-limited,
  **even when you have opted out** — there is no category of self-reported
  information we receive that your engineers cannot see. Opt out with
  `MORSE_SDK_DISABLE_TELEMETRY=1`. Full field-by-field disclosure:
  https://docs.morsehq.dev/sdk/self-diagnostics

### Fixed

- **A context value that raises no longer breaks your call** (MHQ-947).
  `set_context()` and `run(user_metadata=...)` take YOUR values, and the SDK
  is the one that calls `str()` on them — so an object whose `__str__` or
  `__repr__` raises ran that code on the telemetry path and the exception
  escaped into your application. `run(user_metadata=...)` failed at trace
  start, taking the whole `with` block with it. A realistic trigger is an ORM
  object whose `__str__` lazily hits a dead connection.

  Coercion is now guarded per key: a value that raises is dropped and reported
  to us, and **every other dimension still arrives**. `set_context()` also
  gains `@absorb_errors`, which it was the only public export to be missing.

- **Self-diagnostics were lost at interpreter exit** (MHQ-946). `shutdown()`
  stopped the telemetry transport but never drained the diagnostics buffer,
  whose sender is a daemon thread on a 5-second interval — so any process that
  finished inside that window died with its reports unsent, and nothing else
  drained them. That is every script, CLI, serverless invocation, short-lived
  Celery task, and every driver in the adapter matrix; long-running services
  were unaffected, which is why it went unnoticed. Absorbed errors were still
  written to the local logger throughout, so the only visible symptom was an
  empty `sdk_diagnostic_events` for Python.

  This is the Python half of MHQ-927, which fixed TypeScript only. Delivery
  counters are now drained too: they are the sole signal that telemetry is
  being dropped, and they never built a sender on their own.

### Added

- **`claude_agent_sdk` optional extra** (`pip install "morse-ai[claude_agent_sdk]"`),
  floor `>=0.1.0`. The adapter has auto-installed since 2026-06-22 with no extra
  declaring it and the package never installed in CI — its tests ran against
  hand-written mock classes. Installing the real package moved the suite from
  638 passed / 11 skipped to 655 passed / 8 skipped; those package-gated tests
  had been silently skipping.

### Notes

- Framework version support is now governed by an explicit policy —
  `engineering/SDK_VERSION_SUPPORT.md`. The Python SDK's declared floors are
  unchanged in this release; the TypeScript SDK's were raised (breaking) in the
  same cycle. Python's real-package coverage remains partial: 5 test files bind
  to actual packages, the rest use fixtures, and there is no canary lane yet.

## [0.4.0] — 2026-07-31

First public release on PyPI.

### Added

- **Six framework adapters**, each dogfooded end-to-end against a real
  third-party application before release: Anthropic Messages API, Claude Agent
  SDK, OpenAI (raw client), OpenAI Agents SDK, LangChain (LCEL + `bind_tools`),
  and LangGraph.
- `input_data` / `output_data` capture on LLM spans for the Anthropic
  (MHQ-772) and OpenAI (MHQ-774) adapters — prompt and completion payloads are
  now visible in the trace, subject to the redaction config.
- OTLP export path alongside the REST transport, including W3C trace-context
  propagation (`extract_traceparent` / `inject_traceparent`).
- Retry/backoff on the telemetry transport: 3 attempts with jittered
  exponential backoff, and quota feedback read from the `X-Morse-Quota-*`
  response headers.

### Fixed

- Anthropic adapter LLM spans always reported ~0ms duration (MHQ-771).
- OpenAI adapter LLM spans had the same 0ms duration bug.
- Claude Agent SDK sub-agent spawns never finalized when the stream ended
  without a terminal task message — they now finalize via a `ResultMessage`
  fallback (MHQ-783), and in-flight spawn hooks are drained on shutdown
  (MHQ-762).
- API keys are redacted from telemetry under both the current `mhq_` prefix and
  the legacy `av_` prefix, so keys issued before the rename are still scrubbed.

### Changed

- **The SDK version is now declared in exactly one place** (`pyproject.toml`)
  and read back from package metadata at import time. It was previously
  copy-pasted into four locations; the copies could drift from the released
  version and would then misreport `sdk_version` on every ingested span and in
  the `User-Agent` header.
