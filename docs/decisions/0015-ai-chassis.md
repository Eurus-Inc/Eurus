# 0015. AI plane chassis: async Python, a lease for long event handlers, shared conformance tests
Status: accepted · Date: 2026-12-26 · Departs from MBD §6.0.2 (SQLAlchemy Core, OpenTelemetry now), §5.9.5 Table C (PgBouncer), ADR-153 (retry ladder)

## Context
Step 5 builds the Python foundation of the AI plane: the twin of the control chassis (steps 1 to 3). Four problems do not
exist on the control side. Ingestion handlers run for minutes, but the shared outbox protocol holds a transaction open
while a handler runs and our 30 s idle-in-transaction limit ends such a session. The MBD's PgBouncer in transaction
mode would break session locks and `LISTEN`. The AI plane does not create tenants but needs its own tables in each
tenant schema. And two apps implementing the same security rules drift. The owner answered D-5a to D-5p on 2026-12-26
("accept all"), including the explicit yes that D-5d needs.

## Decision
- **D-5a, D-5b:** the chassis is written fresh (only four small pieces of the archived code were still right). Async
  throughout; blocking calls go to a bounded thread pool; CPU-heavy work goes to a process pool, in the worker only.
- **D-5c:** psycopg 3 with plain SQL, no ORM. **Departs from MBD §6.0.2** (SQLAlchemy Core): the control plane uses plain
  SQL too, so both apps read the same way.
- **D-5d: a lease path in the shared outbox protocol.** Three nullable columns on `platform.outbox_deliveries`
  (`claim_token`, `claimed_by`, `claimed_at`), added by the control chassis. A long handler claims a delivery in a short
  transaction (lease 60 s, attempts counted at claim), renews it every 20 s with no transaction open, and applies its
  result in a second short transaction that first checks it still holds the claim token. A worker that lost its lease
  writes nothing. A delivery claimed a sixth time without settling (it crashed the worker 5 times) is parked. The
  existing one-transaction path is unchanged, and it skips leased rows by construction. A graceful shutdown hands a
  running delivery back without using an attempt, and an event whose tenant is disabled (or whose AI tables are not
  migrated yet) waits without using one either.
- **D-5e:** only the control chassis creates platform tables. The AI plane checks they exist at start-up and in readiness.
- **D-5f:** AI tables per tenant are applied by a `migrate` role per release, at start-up for existing tenants, and on
  first use for tenants created later. The AI plane keeps its own record table (`_ai_migrations`).
- **D-5g:** shared conformance cases in `contracts/conformance/` (tokens, request id, problem body, outbox protocol). Both
  apps' test suites run every case.
- **D-5h:** one async task per consumer, each with its own poll cadence, concurrency and run limit; 25 s shutdown grace.
- **D-5i:** an event acts only on the tenant it names: a valid org key and a subject starting with `<orgKey>/`, else it
  is parked at once (`tenant_mismatch`). In both apps, at publish and at consume.
- **D-5j:** the step 5 API has health endpoints and one protected route (`GET /api/v1/ai/context`) that proves the token
  check and the tenant pinning end to end. No AI features.
- **D-5k:** Python 3.12 pinned in the image by digest; no shell in the start command (`python -m eurus_ai`); CI checks
  the lock file matches `pyproject.toml`; every GitHub action pinned by commit SHA; new dependency releases are taken by
  hand and only once they are about a week old.
- **D-5l:** no PgBouncer in the pilot (**departs from MBD §5.9.5 Table C**). The AI plane has two pools: a request pool
  (transactions only, no prepared statements) and a small session pool (session locks, `LISTEN`, readiness), so a
  pooler can be put in front of the request pool later without code changes.
- **D-5m:** `lock_timeout` 3 s in both apps (MBD). Statement limits: AI api 15 s, worker 60 s, migrations off. A
  statement that gives up on a lock answers 503 with `Retry-After`, never 500.
- **D-5n:** JSON logs with the MBD field names (`timestamp`, `level`, `service`, `version`, `env`, `region`, `tenant`,
  `request_id`, ...) and client errors (4xx) at `info`, in both apps. OpenTelemetry traces and metrics come later, in one
  step for both apps (**departs from MBD §6.0.2**, which wants them in every service now).
- **D-5o:** one shared outbound HTTP client: connect 1 s, request 5 s, two retries for safe calls only, a deadline
  header. Circuit breaker and bulkhead at step 9.
- **D-5p:** a disabled organisation gets **403 `EUR-ORG-0403`** in both apps (the control plane answered 401, which tells
  the client to sign in again, which cannot help).
- **Retry ladder:** both apps keep ours (4 s doubling to 300 s, parked after 5 attempts). **Departs from MBD ADR-153**
  (5 s to 30 min, 10 deliveries); the lease makes crashes count towards the cap.

## Consequences
- Long AI work (ingestion, step 7) no longer holds a transaction or a row lock while it waits on a model or a parser.
- A security rule is added once, as a conformance case, and both apps must pass it.
- The control plane changed in small, contract-level ways: three columns, the 403 answer, the event tenant check,
  `lock_timeout`, log field names and levels.
- Revisit PgBouncer at first production (the connection budget passes 100 with two replicas of each role), and the
  retry ladder if operators find 300 s too short for provider outages.

## Alternatives considered
- Re-land the archived chassis: its consumer used retired tables, and its two-phase design let two workers run the same
  event at once.
- One long transaction with a higher idle limit for the worker: holds a connection and a row lock for minutes, and a
  database restart still loses the work.
- Compute first, claim afterwards: two workers could pay for the same model call.
- SQLAlchemy Core (MBD): a second way to write SQL that nothing else in the repository uses.
