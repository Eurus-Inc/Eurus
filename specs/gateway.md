# Spec slice: gateway

**App:** `apps/ai` · **MBD service:** `eurus-model-gateway` · **Source:** MBD §6.15, §12 (ELA v1 §12.3, adapters §12.4,
register §12.7, routing §12.8, metering §12.11, timeouts §12.13), §5.9.5 Table B · **Steps:** 6 (this slice), 11 (real
providers) · **Decision:** [0016](../docs/decisions/0016-model-gateway.md) · **Design:** notes vault `steps/Step 6 Design.md`

The only path from any module to a model. Callers ask for a **model class**, never a model id. Step 6 builds the call
shape, the stream contract, time limits, cancellation, capability checks, vector spaces, usage records and the offline
`local` provider. Real providers, failover, budgets and BYOK come at step 11.

## API prefixes owned

- `/internal/v1/llm` (step 11 or later: the same calls over HTTP, D-6a)
- `/api/v1/models` (step 11: register admin)

## In scope (step 6)

| Area | What |
|---|---|
| Calls | `stream(ChatRequest)` (an `async with` that closes the stream when the block ends), `chat_stream(ChatRequest)`, `chat(ChatRequest)` (collected), `embed(EmbedRequest)`, `count_tokens(ChatRequest)` (estimate), `resolve(class)` — in-process, through `eurus_ai.modules.gateway` only |
| Classes | The 11 MBD classes (ADR-016). A string that is not a class is `EUR-LLM-0016` |
| Call context | `CallContext`: tenant (a `TenantContext`, never a string), purpose (dotted name), request id, prompt id and version (optional until step 13), subject ids (UUIDs), channel, priority |
| Stream | Events with the MBD names (`message.start`, `content.delta`, `reasoning.delta`, `tool_call.*`, `fallback`, `message.end`, `error`). At most one start; **exactly one final event**, `MessageEnd` or `StreamError`, last. A problem found before sending anything is a single `StreamError` |
| Finish reasons | `stop`, `length`, `tool_calls`, `refusal`, `content_filter`, `error`. Refusal and content filter end with `MessageEnd` (ADR-264) |
| Time limits | First token, idle (measured from when the gateway starts waiting, so the caller's own time is not counted; reasoning keeps it alive, not the first-token clock) and total (for embeddings: the whole call, across batches); per purpose (§12.13.1), else per class (Table B); overrides `EURUS_MODEL_GATEWAY_TIMEOUTS`; a caller may only lower them. Running out is `EUR-LLM-0008` |
| Cancellation | Task cancel or early close: provider stream closed under a shield (2 s), usage `cancelled` (`EUR-LLM-0019`), cancellation passed on, also when it arrives during the close |
| Capabilities | Profile per deployment (§12.5). Sampling and reasoning effort dropped with translation notes; output clamped with a note; tools, JSON schema, images refused `EUR-LLM-0002`; estimated input + output over the context refused `EUR-LLM-0009`, before any call |
| Embeddings | Inputs in order, provider-sized batches (profile items and tokens), output count and size checked (`EUR-LLM-0007`), every result carries `vectorSpaceId`; a request naming a space no deployment makes is `EUR-LLM-0001` (ADR-257, AC-LLM-14) |
| Usage | One `UsageRecord` per attempt (§12.11.1 fields), written exactly once on every exit path; no prompt or answer text. Step 6 sink: a structured log line |
| Register | Static: `local-chat` and `local-embed`; every chat class except `vision`, and both embedding classes, route to them; `vision`, `rerank.default`, `ocr` have no route |
| `local` provider | Extractive answers from `<source n>` / `<question>` tags (`prompt_tags.py`), hashed bag-of-words embeddings (1,536 dims, never zero, normalised), scripted faults, chunk size and delay. Only with `EURUS_MODEL_GATEWAY_TEST_ADAPTERS=1`; refused with `EURUS_PLATFORM_ENVIRONMENT` `prod` or `civic` |
| Errors | `EUR-LLM-0001…0019` with the MBD's numbers (D-6i); `GatewayError` is a chassis `Problem` |

## Out of scope (deferred)

| Item | Step |
|---|---|
| Anthropic and OpenAI adapters, `replay` cassettes, retries, failover, breakers, register as configuration, tenant routes, usage ledger table and `eurus.llm.usage.recorded.v1`, price tables and cost, spend cap, HTTP routes | 11 |
| `promptId` required on generative calls (`EUR-LLM-0015`) | 13 |
| Classify, JSON-schema output, tools | 14, 27 |
| Guard-decision header (ADR-301) | 15 |
| BYOK, residency filters, budgets, admission lanes, caches, rerank, OCR, batch | later steps |

## Endpoints

None in step 6 (decision 0016, D-6a). The in-process API uses the ELA v1 names so the routes of MBD §21.13.10 are a thin
layer when added.

## Data owned

None in step 6. From step 11: tenant `model_routes`, `tenant_deployments`, `budgets`, `usage_records`; platform
catalogue, deployments and prices as versioned configuration (decision 0016, D-6j; departs from MBD §6.15's `gateway`
schema).

## Events published and consumed

None in step 6. Step 11: `eurus.llm.usage.recorded.v1` (outbox, with the usage record).

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `EURUS_MODEL_GATEWAY_TEST_ADAPTERS` | unset | `1` enables `local`; refused in `prod` and `civic` |
| `EURUS_MODEL_GATEWAY_TIMEOUTS` | MBD §12.13.1 | JSON overrides per purpose glob |
| `EURUS_MODEL_GATEWAY_LOCAL_DIMS` | 1536 | `local` embedding size (8–2,000) |
| `EURUS_MODEL_GATEWAY_LOCAL_CHUNK_WORDS` / `_DELAY_MS` | 1 / 0 | `local` streaming |
| `EURUS_MODEL_GATEWAY_CLASSES` | all | Optional list narrowing which classes get routes |

## Acceptance checks

- AC-LLM-01: only the gateway imports provider SDKs (boundary check).
- AC-LLM-14: embeddings for vector space V never return another space; no deployment for V → `EUR-LLM-0001`.
- AC-MGW-06: overhead p95 under 25 ms (test with `local`).
- Every ending (normal, each scripted fault, each clock, caller cancel, early close) gives exactly one final event and
  exactly one usage record, and the provider stream is closed once (`tests/test_gateway.py`).
