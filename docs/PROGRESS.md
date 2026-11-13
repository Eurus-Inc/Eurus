# Progress log

Newest first. One entry per working session or milestone. Planned work is in [BUILD-PLAN.md](BUILD-PLAN.md).

## 2026-11-13 (later): first core slice

The spine works end to end, on the real processes: **upload a document, the worker indexes it, ask a question, get a
streamed answer with citations, the turn is stored**. `make e2e` runs it (control, AI api and AI worker as separate
processes over PostgreSQL); CI runs it too.

**Built**
- Control plane: token validation, tenants with per-tenant schemas, datasets, document upload with de-duplication and an
  outbox event, an outbox consumer that feeds indexing status back, conversations with an internal message-append API,
  cursor pagination, problem+json errors, migrations. 42 tests.
- AI plane: gateway with an offline provider, ingestion (text, Markdown, PDF; chunking; embeddings; events), hybrid retrieval
  (vector + keyword, rank fusion), streaming orchestrator (grounded prompt, citations, no-answer rule, per-stage timings).
  45 tests, each key behaviour confirmed by deliberately breaking it and watching a test fail.
- Contracts for both apps (OpenAPI validated), three event schemas, error codes; spec slices for the eight modules involved.
- `tools/dev-token.mjs` (development tokens), `tools/e2e/walking-skeleton.mjs`, drift check for the duplicated platform SQL.
- CI: PostgreSQL service in every job and a new end-to-end job.

**Independent review.** A fresh read-only reviewer found no way to reach another tenant's data, and 15 robustness and
conformance issues. All were verified and fixed with tests, including: unbroken text (CJK, base64) could make a document
unindexable and retried forever; failing events were retried forever and could starve later ones (now 5 attempts, then dead,
with a final `failed` outcome for the document); a failure after the stream began ended silently (now an `error` event);
concurrent identical uploads caused a 500 and an orphan file; oversize bodies were not problem+json; tokens without `exp`
were accepted by the control plane; cursors were not tied to their list; and the worker did not check an object key belongs
to the event's tenant. The review also showed one of my own tests was not exercising the race it claimed to; it now forces it.

**Simplifications** (each with the trigger that replaces it): [decision 0008](decisions/0008-first-slice-simplifications.md).

**Not done**
- No real model provider (Anthropic, OpenAI, Gemini), no Keycloak sign-in, no web screens, no assistants or personas, no guard
  checks, no groundedness check, no re-ranking, no chat history in the prompt.
- Deployed environments cannot yet run this slice: the deploy Compose file has no token key, issuer or shared object
  directory, and nothing has been deployed anywhere.

## 2026-11-13

**Planning**
- Read the Master Build Document and the Build Guide; wrote the 90-day plan for one builder with AI agents ([BUILD-PLAN.md](BUILD-PLAN.md)).
- Decisions recorded in [decisions/](decisions/): monorepo, two apps with nineteen modules, PostgreSQL plus outbox, three environments, local-first, language and latency policy, branch protection for a solo owner.

**Repository** (`github.com/Krsna7/Eurus`)
- Skeleton: `apps/control` (NestJS, 10 modules), `apps/ai` (FastAPI, 9 modules, api and worker roles), `apps/web` (app and widget entry points), `contracts/`, `specs/` (one template per module), `packs/`, `evals/`, `deploy/`.
- Rule checker `tools/check-boundaries.mjs` (module entry points, provider SDKs only in the gateway) with tests; 15 tests passing across the three suites.
- Both back ends start and report their modules on `/healthz/ready`.

**Pipelines and environments**
- Workflows: `ci`, `release` (images to GHCR, deploy to dev), `deploy` (manual to civic and prod), `security` (secret scan, dependency audit), Dependabot with auto-merge for minor and patch updates.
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
