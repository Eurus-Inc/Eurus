# 0010. Control chassis hardening after the reference-repo review
Status: accepted · Date: 2026-12-22

## Context
A review of step 1 (the control chassis) against seven open source platforms found one real bug, and several safety nets
that were missing. The bug: the database pool was closed before the web server stopped, so requests still running at
shutdown lost the database. The missing nets were: request ids, a sealed connection pool, database time limits,
migration checks, readiness detail, and fail-closed configuration. The review raised decisions D-1a to D-1r in the notes
vault (`notes/steps/Review Step 1 vs Reference Repos.md`, `notes/steps/Step 1 Upgrades After Deep Dives.md`). On
2026-12-22 the owner accepted the "lean" answer for all of them and asked for the Must, New and Should items.

## Decision
The owner's answers:
- **D-1a** Request context with AsyncLocalStorage, for logging only. It never feeds authorization.
- **D-1b** A generic two-tenant isolation test, run for every module that owns tenant tables.
- **D-1c** The problem `type` becomes `urn:eurus:error:<code>`. Validation stays 400.
- **D-1d** Tenant migrations stay at start-up for now; revisit at about 50 tenants.
- **D-1e** `Db.pool` becomes private, with `platformQuery` / `ping` / `stats`.
- **D-1f** No repository base class yet.
- **D-1g** An inbound X-Request-Id is kept only if it is 8-128 characters of `[A-Za-z0-9._:-]`; otherwise a UUIDv7 is generated.
- **D-1h** Shutdown grace is 25 s. The pool closes last, readiness turns 503 first, and a hard deadline applies.
- **D-1i** Public readiness answers only `{status}`. The details need PlatformAdmin.
- **D-1j** Migration checksums are added; existing rows are backfilled once. No re-baseline command yet.
- **D-1k** Database limits: statement timeout 15 s, idle-in-transaction timeout 30 s, connect timeout 5 s, pool size 20. All come from config, and migrations are exempt from the statement timeout.
- **D-1l** A tenant that fails to migrate at start-up is skipped and reported. Its requests get 503 until it is fixed.
- **D-1m** The hand-written validation table stays for now.
- **D-1n** An app database role and optional RLS come later, before production.
- **D-1o** Config is strict by default. Dev defaults apply only with `EURUS_DEV_DEFAULTS=1`, and never with `NODE_ENV=production`.
- **D-1p** Trusted proxies come from `EURUS_CONTROL_TRUSTED_PROXIES`; the default is none.
- **D-1q** The boundary rules are a ratchet with a shrink-only baseline (`tools/boundaries-baseline.json`).
- **D-1r** Dev compose ports are bound to 127.0.0.1.

Also adopted:
- unknown query parameters are refused;
- a per-tenant migration lock;
- an error-registry test;
- a migration lint;
- CI concurrency, timeouts and SHA-pinned actions.

## Consequences
- **Safer by default.** A forgotten setting stops start-up instead of running on laptop values. Every log line can be traced to one request. One broken tenant cannot stop the control plane.
- **Developers must set `EURUS_DEV_DEFAULTS=1`.** The Makefile and test scripts already do.
- **The deploy `.env` needs four more values:** cursor secret, issuer, JWKS URL and trusted proxies.
- **Behaviour changes for callers:**
  - Clients that sent stray query parameters now get 400.
  - `/healthz/ready` no longer lists modules.
- **The AI app still uses `about:blank`.** It should follow D-1c when its chassis is built (step 5).
- **Revisit when:** there are about 50 tenants (separate migration job), more than one replica runs (expand/contract for destructive changes), or nested request bodies appear (schema validation from the contract).

## Alternatives considered
- Keep `NODE_ENV=production` as the only strict switch: one missing variable silently turns on dev defaults.
- Fail start-up on any tenant migration error: one bad tenant would take down every tenant.
- Expose the module list publicly: it helps attackers map the system and gives clients nothing.
- Pin actions by tag: a tag can be moved to different code; a commit SHA cannot.
