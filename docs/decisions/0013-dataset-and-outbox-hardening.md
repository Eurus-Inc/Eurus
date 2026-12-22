# 0013. Dataset and outbox hardening after the reference-repo review
Status: accepted · Date: 2026-12-22

## Context
A review of step 3 (dataset, outbox, object store) against seven open source platforms found four defects in the code
as committed (`9a36822`):
- **A1:** a delete whose file removal failed answered 500, although the row and the event were already committed.
- **A2:** a retry re-announced the same identity, and the status consumer applied any result without checking which attempt it answered, so a late result from attempt 1 could overwrite attempt 2.
- **A3:** after an error the upload removed its file even when the commit outcome was unknown, so a committed row could point at a deleted file.
- **A4:** published events were never checked against `contracts/events/`.

It also found that the outbox, which the Python worker will share from step 5, had no back-off, no retention, no way
to share work between replicas and no difference between permanent and transient errors. The review raised decisions
D-3a to D-3p (`notes/steps/Review Step 3 vs Reference Repos.md`, `notes/steps/Step 3 Upgrades After Deep Dives.md`).
On 2026-12-22 the owner accepted the lean answer for all of them and asked for the "now", "before step 5" and
"before step 7" blocks.

## Decision
The owner's answers:
- **D-3a** One-step upload stays. Two-phase upload comes above 100 MB or with the S3 adapter.
- **D-3b** A stuck-document sweeper and an orphan-file sweeper, now.
- **D-3c** The first bytes must match the declared type (`EUR-DS-4152`), the extension must fit it, and the file name is cleaned (control characters and path separators removed, 200 bytes at most).
- **D-3d** After a failed upload, the file is removed only if no row points at it, checked on a fresh connection. When in doubt it is kept for the orphan sweep.
- **D-3e** No `deleting` status or background delete for now.
- **D-3f** The same bytes under a new name keep the old title. This is stated in the API contract and the spec.
- **D-3h** The outbox becomes a stateful delivery table before step 5: one row per (consumer, event) with state, attempts, `available_at` and the last error. Claims use `FOR UPDATE SKIP LOCKED`, back-off is `min(300 s, 4·2^attempts)`, and a delivery is parked after 5 attempts. A `PermanentError` parks it at once. The protocol is written in `contracts/events/README.md` for the Python side.
- **D-3i** `attempt` on documents and on the `uploaded`, `indexed` and `failed` events (additive, still `.v1`). A result is applied only to the attempt it names.
- **D-3j** The file write moves out of the database transaction together with the S3 adapter. Only A3 is fixed now.
- **D-3k** Per-tenant document and byte limits (`EUR-DS-4091`), counted under a per-tenant lock inside the upload transaction.
- **D-3l** Event schemas are checked in tests now (ajv, JSON Schema 2020-12). Checking at consume time comes later.
- **D-3m** The worker will read files directly from the S3-compatible store with a prefix-scoped credential (with the S3 adapter).
- **D-3n** Events every consumer has applied are deleted after 14 days. Un-parking is an operator command (`npm run outbox:unpark`), with no API.
- **D-3o** A document stuck in `indexing` for 30 minutes is retried as a new attempt. After 3 attempts it is `failed` with `EUR-DS-4081`.
- **D-3p** `ObjectStore` gains `list(prefix)` and `exists` now. The rest comes with the S3 adapter.

The deletion rules (exact ids, never an empty filter, deterministic chunk ids from `(documentId, attempt, n)`, a late
`indexed` for a deleted document re-announces the deletion) are written into `specs/dataset.md` so steps 7 and 8 follow them.

Background jobs (retention, both sweepers) run on one replica at a time through a session advisory lock
(`Db.withSessionLock`). A broken tenant is logged and skipped, never stopping a job for the others. Jobs act as a
system identity (`tenantContextForJob`, decision 0012).

The outbox delivery design and its SQL are adapted from LiteLLM's spend-log delivery table. This is credited in
`THIRD_PARTY_NOTICES.md` and in the header of `apps/control/src/chassis/outbox.ts`. The rest is our own code.

## Consequences
- **Results are matched to attempts.** A late or duplicate result cannot overwrite a newer attempt, and a retried document is a new identity for ingestion.
- **One bad event no longer costs anything.** Permanent errors park at once; transient ones back off instead of retrying every poll.
- **Several workers can share one queue.** The control app and the Python worker, or two replicas, claim different deliveries without waiting on each other.
- **The outbox stops growing.** Retention keeps only what is recent or not yet handled.
- **Parked events need a human.** They show up in the readiness details and stay until someone un-parks them.
- **The old tables stay for now.** `platform.inbox` and `platform.outbox_failures` are no longer written. Their rows were carried into the new table, and they will be dropped in a later contract step.
- **Uploads can now be refused for reasons that were allowed before:** a wrong extension, content that does not match its type, or an organization over its limits.

## Alternatives considered
- Keeping the inbox and failure tables: no back-off, no shared work between replicas, and no retention.
- A message broker (Redis streams, RabbitMQ) for delivery: one more system to run, and the event would no longer commit with the change it describes.
- `contentVersion` instead of a new `attempt` field: it means a new version of the content, not a new try at the same content.
- An API endpoint for un-parking: another privileged route to protect, for something an operator does rarely.
