# 0016. Model gateway: in-process API shaped like ELA v1, one final stream event, MBD error numbers
Status: accepted · Date: 2026-12-26 · Departs from MBD §6.15 (register schema `gateway`) and §12.3 (HTTP-only internal API, for now)

## Context
Step 6 builds the model gateway with the offline `local` provider, so steps 7 to 10 can be built without keys. The call
shape must be final now: every later AI step calls it, and changing it at step 11 would touch every call site. The MBD
describes the gateway as a separate service with an HTTP API (ELA v1); our AI plane is one app (decision 0002). The MBD
also disagrees with itself on time limits (per class in Table B, per purpose in §12.13.1), the overhead target (25 ms
and 50 ms), the "all deployments down" code, and the register's store; and its error numbers break our "module codes
start at 1000" rule. The owner asked to implement step 6 on 2026-12-26, which takes the design's leans D-6a to D-6p.

## Decision
- **D-6a:** callers use in-process functions (`chat_stream`, `chat`, `embed`, `count_tokens`, `resolve`) whose
  fields and events have exactly the ELA v1 names. The `/internal/v1/llm/*` routes come when a caller outside the AI app
  needs them.
- **D-6b:** every call carries a `CallContext`: the tenant as a `TenantContext`, a purpose, a request id and subject
  ids. `promptId` is optional until the prompt registry (step 13).
- **D-6c:** a stream is typed events with exactly one final event (`MessageEnd` or `StreamError`); never an exception
  after the start. A refusal or content filter is a `MessageEnd`.
- **D-6d:** three clocks (first token, idle, total); per purpose first, Table B by class as fallback; callers may only
  lower them.
- **D-6e, D-6f:** `local` exists only with `EURUS_MODEL_GATEWAY_TEST_ADAPTERS=1`. It is refused in `prod` and `civic`,
  and allowed in `dev` until step 11. It has scripted faults for tests.
- **D-6g:** `local` embeddings are 1,536 dimensions, production's `embed.default` size.
- **D-6h:** one usage record per attempt, written on every exit path; a log sink now, the ledger table at step 11.
- **D-6i:** codes the MBD defines keep the MBD's numbers (`EUR-LLM-0001…0019`, `EUR-ORG-0403`, `EUR-ORG-0409`); the
  1000-or-more rule is for codes we invent. This also settles the old open decision D8.
- **D-6j:** at step 11 the platform catalogue, deployments and prices are versioned configuration, not a platform
  schema (only the control chassis creates platform tables, D-5e). Tenant routes, BYOK, budgets and usage go in
  tenant schemas. **Departs from MBD §6.15.**
- **D-6k, D-6l:** capability checks with translation notes now; token estimate `ceil(chars/3.5)`; context checked
  before any call.
- **D-6m:** the prompt tags `local` reads live in `gateway/prompt_tags.py`, used by the orchestrator.
- **D-6n, D-6o:** `chat()` collects the stream. Rerank, OCR, classify, batch, tools, JSON schema, BYOK, budgets,
  retries, failover and caches wait for their steps.
- **D-6p:** overhead target p95 25 ms (the stricter MBD figure).

## Consequences
- Steps 7 to 10 code against the final call shape; step 11 adds adapters, retries, failover and the ledger behind it.
- Datasets embedded by `local` are in their own vector space and must be re-embedded when a real model takes over;
  that is what the vector-space lock is for.
- Revisit D-6a when a service outside the AI app needs model calls (for example the control plane at step 13).

## Alternatives considered
- A general-purpose LLM proxy as the gateway in the path: loses tenant and purpose semantics; the MBD rejects it (ADR-250).
- Raising exceptions from inside streams: two ways to handle an ending, and the SSE layer would have to translate.
- Renumbering the MBD's codes to 1000+: a second vocabulary that drifts from the MBD and the front end.
