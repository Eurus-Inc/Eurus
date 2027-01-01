# Progress log

Newest first. One entry per working session or milestone. Planned work is in [BUILD-PLAN.md](BUILD-PLAN.md).

## 2026-12-31 (step 9 piece 9.0: the chat contract, in review)

The contract for step 9 is written before any of its code ([decision 0021](decisions/0021-step-9-grounded-turn.md),
[spec](../specs/orchestrator.md)). The stream's seven events and their data, the JSON result, `GET /api/v1/chat/turns/{turnId}`,
`eurus.chat.turn.completed.v1`, five more EUR-CHAT codes, and the conversation store's additions (a writer token on the
lease, heartbeat outcomes, the text so far, read-time expiry, richer citations). Every terminal event says how the save
ended (saved, unconfirmed, superseded). Nine example turns in `contracts/conformance/chat-turn.json` are checked against
the contract by a new test.

## 2026-12-31 (orchestrator entry points, in review)

The orchestrator's entry layer is built ([decision 0020](decisions/0020-orchestrator-entry-points.md),
[spec](../specs/orchestrator.md)): one front door for every surface, with the surface taken from the token (never the
body) and a turn policy chosen by code. Entry points: the chat route (`POST /api/v1/chat/conversations/{id}/turns`,
streamed or returned as JSON for API callers), reconnect and Stop; `run_turn` in process (evaluation); and messaging
scaffolding (adapter interface, hub, Markdown-safe splitting, the `chat_deliveries` delivery ledger with retries and
recovery, a loopback adapter). Limits, the busy rule (reject or queue) and exactly one terminal event per turn. The
answer pipeline is a placeholder that ends every turn with EUR-CHAT-5030 until step 9's pieces replace it.

## 2026-12-28 (step 8 retrieval, in review)

Retrieval is built ([decision 0018](decisions/0018-retrieval.md), [spec](../specs/retrieval.md)): `retrieve()` for the
orchestrator, `neighbours()` for step 9's context assembly, and `POST /api/v1/search` for dataset managers and builders.
One SQL statement per embedding space runs the meaning search (exact up to 20,000 chunks, the space's HNSW index above)
and the word search (strict `websearch_to_tsquery` in both keyword configurations, relaxed below 10 hits), so both see
one snapshot. RRF chooses a pool of topK × 2; the score is the cosine in [0, 1], cut at the space's floor (or the
request's), at most 4 chunks per document, in falling score order. An empty answer says why (`no_ready_documents`,
`no_candidates`, `below_threshold`); a space that cannot embed the question is skipped and reported, all failing is
`503 EUR-RET-0503`, and the 4 s deadline (1,500 ms embedding, 2,000 ms statement, a bounded pool wait) ends in
`504 EUR-RET-5041`. Every row is checked against the scope again before it leaves. One query log row per search (30
days). Ingestion's migration 2 adds `overlap_chars` to its chunk view; the chassis `tenant_tx` gains an optional pool
wait. A fixed evaluation set (30 questions, recall at 8 = 1.00) and a 20,000-chunk benchmark (p95 114 ms) run with the
tests. 417 AI tests (1 Linux-only skipped) and 277 control tests pass; 32 of 33 mutations of the key rules are caught
(the last is equivalent). An independent review found a snippet builder that could stall the server on a long
question, a query log write that could delay the answer past its deadline, an empty document filter that meant "all",
an embedding cut by the deadline answering 503 instead of 504, and smaller problems; all fixed with tests.

## 2026-12-27 (step 7 ingestion, in review)

Ingestion is built ([decision 0017](decisions/0017-ingestion.md), [spec](../specs/ingestion.md)): the uploaded event is
handled on the outbox lease path (fetch, parse, chunk, embed, write, then one switch transaction), the deleted event on
the short path (tombstone and removal in one transaction). Chunks are written under a new index version behind an
active-version pointer, so readers see one complete version (the previous one stays searchable during a re-index), and
a fence (`latest_attempt` plus the tombstone) stops late or deleted work. Parsing runs in a killable child process per
document (JSON only, no secrets, time and memory limits). Text, Markdown (CommonMark) and PDF text layers (pypdfium2:
passwords, scans, garbage fonts, page furniture, outline sections) are supported; the chunker follows the MBD's
structure strategy with page ranges. Vectors are made in the dataset's locked space, retried, reused by content hash,
and each space gets its partial HNSW index. Failures carry `EUR-ING-1001…1019`; the last delivery attempt answers
`failed` instead of parking. Read-only routes show jobs, chunks and the processing log. The deployed and local compose
files now share one `objects` volume between control and the AI worker. 298 AI tests (1 Linux-only skipped locally) and
277 control tests pass. An independent review found 10 problems (an endless child answer that waited for the time
limit, a PDF re-opened on every page after a memory peak, two processes fighting over an index build, a table header
repeated into thousands of chunks, and others); all fixed with tests, except one design question left for the owner.

## 2026-12-26 (step 6 model gateway, in review)

The model gateway is built with the offline `local` provider ([decision 0016](decisions/0016-model-gateway.md),
[spec](../specs/gateway.md)): callers ask for a model class through `chat_stream`, `chat`, `embed` and `count_tokens`
with a call context. Streams use the MBD's event names and always end with exactly one `MessageEnd` or `StreamError`.
Three time limits (first token, idle, total, per purpose), cancellation that closes the provider stream and is metered,
capability checks with translation notes, vector space ids on every embedding, provider-sized batches with count checks,
and one usage record per attempt on every exit path. `local` answers extractively with citations, embeds at 1,536
dimensions (never the zero vector), can script every failure, and is refused in `civic` and `prod`. The 18 `EUR-LLM`
codes are registered with the MBD's numbers (this also settles D8). 205 AI and 277 control tests pass; 19 of 19
mutations of the gateway's rules caught. An independent review found 9 problems (a cancellation swallowed while closing
the provider, the idle clock counting the caller's own time, an embedding limit applied per batch instead of per call,
and others); all fixed with tests.

## 2026-12-26 (step 5 AI plane chassis, in review)

The Python foundation of the AI plane is built ([decision 0015](decisions/0015-ai-chassis.md)): strict settings, JSON
logs with the MBD field names, problem+json errors, a database layer with two pools (transactions; session locks and
`LISTEN`) and tenant pinning, a resilient key cache and token checks, permissions, the outbox (publish, a short path
and a new **lease path** for long handlers), per-tenant migrations, a shared HTTP client, thread and process pools,
health and graceful shutdown, and three roles from one image (`api`, `worker`, `migrate`) started without a shell.
One protected route (`GET /api/v1/ai/context`) proves the token check and tenant pinning end to end; no AI features.
Shared rules are now data in `contracts/conformance/` (tokens, request ids, error bodies, the outbox protocol) and
both apps run them. The control plane changed in small, contract-level ways: three lease columns on
`platform.outbox_deliveries`, 403 `EUR-ORG-0403` for a disabled organisation (was 401), an event tenant check at
publish and before every handler, `lock_timeout` 3 s with a 503 answer, MBD log field names and refused tokens at
info. Supply chain: Python base image pinned by digest, all GitHub actions pinned by SHA, `uv lock --check` in CI,
releases younger than 7 days refused by `uv`, read-only root file system and an `ai-migrate` job in the deploy stack.
277 control tests and 149 AI tests pass (the Python suite now runs against PostgreSQL in CI); 30 of 30 mutations of
the lease, tenant and token rules caught. An independent review found 12 problems (a header that crashed the api with
a bare 500, the worker not migrating a new tenant first, a disabled tenant's events parked after a minute, and
others); all fixed with tests.

## 2026-12-24 (Dependabot removed)

At the owner's request: `.github/dependabot.yml` and the `dependabot-automerge` workflow are deleted, so no bot opens or
merges update pull requests any more. The one harmful change it had merged is undone: the AI image is back on Python 3.12
(it had been moved to 3.15, while `.python-version` and the MBD say 3.12). Its other merged updates (small library
version bumps) are kept. Dependency updates are now made by hand; the weekly `security` audit still reports known
vulnerabilities.

## 2026-12-23 (step 4 conversation store, in review)

Conversation module built ([decision 0014](decisions/0014-conversation-store.md), [spec](../specs/conversation.md)):
conversations, turns, messages, feedback and per-tenant settings, plus the orchestrator-facing turn engine (begin,
heartbeat, Stop, finalize). The answer row is the turn lock (one answer being written per conversation), with a 60 s
lease, takeover and a sweeper; retry records make every turn request safe to repeat. Up to 3 answer variants per turn;
edit of the last question keeps the earlier version viewable; delete windows of 24 hours, 7, 30 (default) or 90 days
with an hourly purge and 90-day retention. 15 routes, 6 tables, 6 event contracts, 10 error codes. 222 control tests
pass; 21 of 21 mutations of the key rules caught. An independent review found 8 problems (a lock-order deadlock,
two shown variants in a race, missing indexes, retention racing a resumed chat, and others); all fixed with tests. Not built: streaming and the public turn endpoint (step 9).

## 2026-12-22 (step 3 hardening, in review)

Dataset and outbox hardened ([decision 0013](decisions/0013-dataset-and-outbox-hardening.md)). Fixed four defects:
- a delete answered 500 when removing the file failed;
- a late result from an old attempt could overwrite a newer one;
- a failed upload could delete the file of a committed row;
- events were never checked against their contracts.

The outbox is now a delivery table per (consumer, event) with `SKIP LOCKED` claims, back-off, parking, permanent
errors, hourly retention, a backlog view and an un-park command. Its protocol for the Python worker is in
`contracts/events/README.md`.
Also added: an `attempt` on documents and events, stuck-document and orphan-file sweepers (one replica, broken tenants
skipped), per-tenant limits, content and file-name checks, and deletion rules in the spec. 190 control tests pass. The
mutation check killed 20 of 20 mutants after three tests were strengthened.

## 2026-12-22 (step 2 hardening, in review)

Token validation hardened ([decision 0011](decisions/0011-token-validation-hardening.md)); system and service identity designed
([decision 0012](decisions/0012-system-context-and-service-identities.md)). Fixed two defects:
- a tenant token carrying PlatformAdmin could create organisations;
- a sign-in provider outage gave every request 401, and a database error in the org check gave 500.

The key list now survives provider outages (last good keys for up to 1 h, back-off, one refresh on rotation). We answer
503 + Retry-After when we cannot check a token. Also added: a maximum token age and refusal of a future `iat`; refusal
reasons in the log only; a central permission table with `@Permission` on every route (fail closed); reserved org keys.
The fail-closed rule and the audience-per-token-kind rule are in the identity spec. 171 control tests pass, and the
mutation check killed 14 of 14 mutants after two redundant code paths were removed.

## 2026-12-22 (step 1 hardening, in review)

Control chassis hardened after the reference-repo review ([decision 0010](decisions/0010-control-chassis-hardening.md)).
The shutdown order bug is fixed. Also added: request ids and JSON logs with request context; a private connection pool
with database time limits; migration checksums, version checks and a per-tenant lock; skip-and-report for a broken
tenant; bare public readiness plus admin details; fail-closed configuration; trusted proxies; refusal of unknown query
parameters; a generic isolation test; an error-registry test; a migration lint; a ratchet boundary check;
localhost-only dev ports; and CI hardening. 150 control tests pass. A manual mutation check killed 20 of 20 mutants.

## 2026-11-13 (working method)

Changed how the work is done: one service per step, a review gate after each, ordered steps instead of a calendar
([decision 0009](decisions/0009-service-by-service-review-gate.md), [build plan](BUILD-PLAN.md) sections 5 and 6). The large first
slice is archived as the tag `archive/core-walking-skeleton` and is being re-cut into steps 1-10. Merged steps are listed here, one line each.

## 2026-11-13

**Planning**
- Read the Master Build Document and the Build Guide; wrote the 90-day plan for one builder with AI agents ([BUILD-PLAN.md](BUILD-PLAN.md)).
- Decisions recorded in [decisions/](decisions/): monorepo, two apps with nineteen modules, PostgreSQL plus outbox, three environments, local-first, language and latency policy, branch protection for a solo owner.

**Repository** (`github.com/Krsna7/Eurus`)
- Skeleton: `apps/control` (NestJS, 10 modules), `apps/ai` (FastAPI, 9 modules, api and worker roles), `apps/web` (app and widget entry points), `contracts/`, `specs/` (one template per module), `packs/`, `evals/`, `deploy/`.
- Rule checker `tools/check-boundaries.mjs` (module entry points, provider SDKs only in the gateway) with tests; 15 tests passing across the three suites.
- Both back ends start and report their modules on `/healthz/ready`.

**Pipelines and environments**
- Workflows: `ci`, `release` (images to GHCR, deploy to dev), `deploy` (manual to civic and prod), `security` (secret scan, dependency audit), Dependabot with auto-merge for minor and patch updates (removed 2026-12-24).
- Environments `dev`, `civic`, `prod` created in GitHub with deployment limited to `main`. No servers yet, so deploys are skipped with a warning.
- Branch protection rule set on `main`. Pull requests #1 and #2 opened; the first run found and fixed a failing secret-scan step.

**Local environment**
- Colima, Docker CLI and Compose installed through the native Homebrew; PostgreSQL with pgvector and Redis running healthy; other stores are optional groups.

**Claude setup**
- Project instructions (`CLAUDE.md` at the root and in each app and `contracts/`), skills (`pre-pr-review`, `new-module`, `slice-spec`, `add-endpoint`, `record-decision`), subagents (`rules-reviewer`, `spec-slicer`), and hooks that block pushes to `main`, force pushes and attribution lines and re-run the boundary check after edits.

**Not done yet**
- Week 1 of the plan: sign-in with the tenant claim (Keycloak), shared database, Redis and outbox pieces.
- No business endpoint, table, authentication or model call exists. Every module is a skeleton.
- None of the pipelines has deployed anywhere; no server exists.
