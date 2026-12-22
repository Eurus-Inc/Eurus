# Progress log

Newest first. One entry per working session or milestone. Planned work is in [BUILD-PLAN.md](BUILD-PLAN.md).

## 2026-12-22 (step 3 hardening, in review)

Dataset and outbox hardened ([decision 0013](decisions/0013-dataset-and-outbox-hardening.md)). Fixed four defects:
- a delete answered 500 when removing the file failed;
- a late result from an old attempt could overwrite a newer one;
- a failed upload could delete the file of a committed row;
- events were never checked against their contracts.

The outbox is now a delivery table per (consumer, event) with `SKIP LOCKED` claims, back-off, parking, permanent
errors, hourly retention, a backlog view and an un-park command. Its protocol for the Python worker is in
`contracts/events/README.md`. The design and SQL are adapted from LiteLLM (credited in `THIRD_PARTY_NOTICES.md`).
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
