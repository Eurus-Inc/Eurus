# Architecture

Summary of the shape of the system as built so far. The authority for detail is the MBD; where this document
and the MBD differ, the difference is explained in a decision record.

## Shape

```
web / widget / Teams ──► Caddy ──► eurus-control (NestJS, 10 modules) ──┐
                              └──► eurus-ai api (FastAPI, 9 modules) ───┼──► PostgreSQL + pgvector
                                   eurus-ai worker (same image) ────────┤    Redis · MinIO · Neo4j
                                                                        └──► model providers (via gateway only)
```

| App | Modules |
|---|---|
| `apps/control` | tenant, identity, dataset, assistant, conversation, governance, notification, analytics, liveagent, workflow |
| `apps/ai` | gateway, ingestion, retrieval, orchestrator, guardrails, evaluation, knowledge, agentruntime, connectorhub |

Each module is one MBD service: same name, API prefix and data ownership. See [`specs/README.md`](../specs/README.md).

## Rules

1. The tenant comes only from the validated token. Repositories take a `TenantContext`.
2. Every model call goes through the `gateway` module, by model class.
3. A module is imported only through its public entry point. Both rules 2 and 3 are checked by `tools/check-boundaries.mjs` in CI and by a hook while editing.
4. One owning module per table.
5. Every user-visible answer passes the guard checkpoints.
6. Destructive tool actions always need human approval.

## Keeping modules replaceable

Modules sit in two processes today, but each can become its own service, and each can be rewritten in
another language, as long as the following stays true:

- **Contracts are the only coupling.** Everything a module offers is in `contracts/` (HTTP paths, event schemas). A module never reaches into another module's code, tables or private types.
- **Cross-module calls go through a small interface** (a "port") that is declared by the caller and implemented today by a direct function call. Replacing it with an HTTP client changes one file.
- **Contract tests run against the contract**, not against the implementation, so a rewrite can be checked against the same tests.
- **No shared in-memory state** between modules; shared state lives in PostgreSQL or Redis.

How hard a rewrite would be:

| Easy to port | Tied to Python libraries |
|---|---|
| gateway, retrieval, orchestrator, and all ten control-plane modules (their logic is language-neutral; only the NestJS chassis is TypeScript-specific) | ingestion (document and OCR parsers), guardrails (PII detection), agentruntime (LangGraph), evaluation (judge and metric libraries) |

## Latency

Where the time goes in a chat turn: model first-token time is seconds; retrieval and re-ranking are tens to
hundreds of milliseconds; the application's own code is a few milliseconds. The MBD targets, at the 95th
percentile, are first token within 3.5 s on the standard model class and 2.0 s on the fast class, and a full
answer within 15 s.

Starting allocation for the first token on the standard class (a proposal, to be replaced by measurements):

| Stage | Budget |
|---|---|
| Edge, auth, routing | 50 ms |
| Input guard checks | 150 ms |
| Query rewrite (fast model, skipped for short follow-ups) | 300 ms |
| Retrieval: vector + lexical + fusion | 400 ms |
| Re-rank | 150 ms |
| Prompt assembly | 50 ms |
| Model first token | remainder (about 2.4 s) |

Practices that keep it fast:

- Stream every answer; send the first token as soon as it exists.
- Run independent stages in parallel (retrieval channels, input guard with query rewrite).
- Reuse connection pools and provider clients; set a timeout on every outbound call.
- Cache what repeats: embeddings of queries, retrieval results, tenant settings.
- Use the fast model class for classification, rewriting and routing.
- Add an index before adding hardware; check query plans for every retrieval query.
- Trace every turn (OpenTelemetry) and record per-stage timings, so a slow turn explains itself.

Moving a component to a faster language is the last step, taken only when a trace shows its own code, not
waiting on the model or the database, is the bottleneck. See decision 0006.
