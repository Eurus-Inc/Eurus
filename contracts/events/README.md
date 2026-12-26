# Events and the outbox protocol

Modules talk to each other through **events** written to the PostgreSQL outbox. This page is the contract both apps
follow: the TypeScript control plane (`apps/control/src/chassis/outbox.ts`) and the Python AI plane
(`apps/ai/eurus_ai/chassis/outbox.py`).
Two implementations must behave the same, so the rules are written here once (decision D-3h, review item B4).

## The event

- Every event type has a JSON Schema in this folder: `eurus.<domain>.<entity>.<verb>.v<n>.json`. It describes `data`.
- Events are thin: ids, state and counts. Never content.
- A test validates every event the control plane publishes against its schema
  (`apps/control/src/events.contract.test.ts`).
- A change that breaks a schema needs a new version (`.v2`). Adding an optional field does not.

## Tables (schema `platform`, owned by the control chassis)

| Table | Purpose |
|---|---|
| `outbox(id uuid, org_key text, type text, subject text, data jsonb, created_at)` | One row per event. Written by the producer **in the same transaction as the change it describes**. `id` is a UUIDv7. |
| `outbox_consumers(name text pk, types text[], updated_at)` | Every consumer and the types it reads. A consumer upserts its row when it starts. Retention uses it. |
| `outbox_deliveries(consumer, event_id, state, attempts, available_at, last_error, created_at, applied_at, claim_token, claimed_by, claimed_at)` | One row per (consumer, event): the delivery state machine below. Primary key `(consumer, event_id)`. The last three columns are used only by the lease path. |

`inbox` and `outbox_failures` are the first version of delivery tracking. They are no longer written, and will be
dropped later.

## Publishing (any language)

```sql
INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES ($uuid7, $orgKey, $type, $subject, $data::jsonb);
```
Run it inside the same transaction as your own change. If that transaction rolls back, the event never existed.

## Consuming: the protocol every consumer follows

1. **Register:**
   ```sql
   INSERT INTO platform.outbox_consumers (name, types) VALUES ($name, $types)
   ON CONFLICT (name) DO UPDATE SET types = EXCLUDED.types, updated_at = now();
   ```
2. **Enrol new events, on every pass:**
   ```sql
   INSERT INTO platform.outbox_deliveries (consumer, event_id, available_at)
   SELECT $name, o.id, o.created_at FROM platform.outbox o
    WHERE o.type = ANY($types)
      AND NOT EXISTS (SELECT 1 FROM platform.outbox_deliveries d WHERE d.consumer = $name AND d.event_id = o.id)
   ON CONFLICT DO NOTHING;
   ```
3. **Claim one delivery and handle it, in ONE transaction:**
   ```sql
   BEGIN;
   SELECT d.event_id, d.attempts, o.* FROM platform.outbox_deliveries d JOIN platform.outbox o ON o.id = d.event_id
    WHERE d.consumer = $name AND d.state = 'pending' AND d.available_at <= now()
    ORDER BY d.available_at, d.event_id LIMIT 1
    FOR UPDATE OF d SKIP LOCKED;
   -- run the handler: its own writes use this same transaction
   UPDATE platform.outbox_deliveries SET state = 'applied', applied_at = now(), last_error = NULL
    WHERE consumer = $name AND event_id = $eventId;
   COMMIT;
   ```
   `SKIP LOCKED` lets several workers share the queue without waiting on each other. Because the claim, the effect
   and "applied" commit together, an event's effect happens exactly once.
4. **On failure:** roll the transaction back (the handler's writes disappear). Then, in a new transaction, record the
   attempt. This is a compare-and-set on the `attempts` you read, so the same failure is never counted twice:
   ```sql
   UPDATE platform.outbox_deliveries
      SET attempts = attempts + 1, last_error = $error,
          available_at = now() + make_interval(secs => LEAST(300, 4 * power(2, LEAST(attempts, 8)))),
          state = CASE WHEN $permanent OR attempts + 1 >= 5 THEN 'parked' ELSE 'pending' END
    WHERE consumer = $name AND event_id = $eventId AND state = 'pending' AND attempts = $attemptsRead;
   ```
   - **Transient errors** (a dependency down, a timeout) back off: 4 s, 8 s, 16 s, … up to 300 s. They are parked after 5 attempts.
   - **Permanent errors** (an invalid org key, a payload that breaks the contract) are parked at once. In TypeScript, throw `PermanentError`; the Python worker must have the same class.
5. **Handlers must be safe to run again.** A crash after the effect but before COMMIT rolls both back, so the event is
   simply retried. A handler that calls an outside system (a model, a vector store) must make that call idempotent,
   for example with deterministic chunk ids.
6. **Check the tenant before the handler runs (decision 0015, D-5i).** `org_key` goes into SQL as a schema name, so it
   must match `^[a-z0-9]{3,32}$`, and the `subject` must start with `<org_key>/`. Anything else is parked at once with
   `last_error` starting `tenant_mismatch`, without calling the handler: a bug or a forged row must never act on another
   tenant. Publishers check the same rule before they write. The handler takes the tenant only from `org_key`, never
   from `data`.

## Long handlers: the lease path (decision 0015, D-5d)

The one-transaction path above holds a transaction and a row lock while the handler runs. That is right for a handler
of a few milliseconds and impossible for one that waits minutes on a parser or a model: our
`idle_in_transaction_session_timeout` (30 s) ends the session. A consumer whose handler waits on anything outside the
database uses the lease path instead. Only the AI plane implements it; a consumer uses one path or the other, never both.

A leased delivery is still a `pending` row. Its `available_at` is in the future and its `claim_token` is set, so every
claim query (`available_at <= now()`) skips it until the lease runs out. No new state exists.

1. **Claim** (short transaction). Attempts are counted here, so a worker that crashes on an event every time still
   reaches the cap:
   ```sql
   UPDATE platform.outbox_deliveries d
      SET available_at = now() + make_interval(secs => $lease),   -- 60 s by default
          claim_token = $token, claimed_by = $worker, claimed_at = now(), attempts = d.attempts + 1
    WHERE (d.consumer, d.event_id) = (
            SELECT consumer, event_id FROM platform.outbox_deliveries
             WHERE consumer = $name AND state = 'pending' AND available_at <= now()
             ORDER BY available_at, event_id LIMIT 1 FOR UPDATE SKIP LOCKED)
   RETURNING d.event_id, d.attempts;
   ```
   If the returned `attempts` is above 5, the five claims before it never settled (each one crashed or hung the
   worker): park it with `last_error = 'crashed or timed out 5 times'` instead of running it again.
2. **Check the tenant** (rule 6), then run the handler with **no transaction open**.
3. **Heartbeat** every lease ÷ 3 (20 s), outside any transaction:
   ```sql
   UPDATE platform.outbox_deliveries SET available_at = now() + make_interval(secs => $lease)
    WHERE consumer = $name AND event_id = $id AND claim_token = $token AND state = 'pending';
   ```
   0 rows means the lease is lost (it ran out and someone else claimed it, or an operator parked it): stop the work.
4. **Apply** (short transaction, together with the handler's own writes and any events it publishes):
   ```sql
   BEGIN;
   SELECT 1 FROM platform.outbox_deliveries
    WHERE consumer = $name AND event_id = $id AND claim_token = $token AND state = 'pending' FOR UPDATE;
   -- no row: the lease is lost. ROLLBACK and discard the result.
   -- the handler's writes, in the tenant's schema
   UPDATE platform.outbox_deliveries SET state = 'applied', applied_at = now(), last_error = NULL, claim_token = NULL
    WHERE consumer = $name AND event_id = $id AND claim_token = $token;
   COMMIT;
   ```
5. **Fail** (short transaction). The attempt was already counted at claim, so the back-off is the same ladder as above:
   ```sql
   UPDATE platform.outbox_deliveries
      SET last_error = $error, claim_token = NULL,
          available_at = now() + make_interval(secs => LEAST(300, 4 * power(2, LEAST(attempts - 1, 8)))),
          state = CASE WHEN $permanent OR attempts >= 5 THEN 'parked' ELSE 'pending' END
    WHERE consumer = $name AND event_id = $id AND claim_token = $token AND state = 'pending';
   ```
6. **Run limit.** A handler that runs longer than its consumer's limit (10 minutes by default) is cancelled and counted
   as a failure.
7. **Shutdown.** A worker that stops while a handler runs hands the delivery back at once: `attempts - 1`,
   `claim_token = NULL`, `available_at = now()`, still only `WHERE claim_token = $token`. Stopping a worker is not the
   event's fault, so rolling deploys during long runs never park an event.

**A tenant that cannot be served right now** (the AI plane checks this before every handler and again inside the apply
transaction): its organisation is disabled, or its AI tables are not migrated yet. The delivery then waits 60 s and
tries again **without using an attempt** (the lease path gives back the attempt its claim counted), so an organisation
disabled for a week never has its events parked. Nothing is applied to a disabled organisation.

Because only the holder of the current claim token can apply, a worker that stalls, loses its lease and wakes up later
finds 0 rows and writes nothing; the new holder's result is the only one that commits. Handlers must still be safe to
run again (rule 5): a takeover repeats the computation.

## Conformance cases

`contracts/conformance/outbox.json` describes the protocol as steps and expected states. The control plane's tests run
the cases for the one-transaction path; the AI plane's tests run every case. A change to this page needs a matching case.

## Parked deliveries

- They are visible in `GET /healthz/ready/details` (field `outbox`, PlatformAdmin token), as pending and parked counts per consumer.
- An operator retries one with `npm run outbox:unpark --workspace apps/control -- <consumer> <eventId>`. That sets it back to `pending` with 0 attempts. There is no API for this (decision D-3n).

## Retention

Every hour, events older than `EURUS_CONTROL_OUTBOX_RETENTION_DAYS` (default 14) are deleted together with their
delivery rows, but only when **every** registered consumer of their type has applied them. Pending and parked
deliveries are never deleted by age. Only one replica runs retention at a time (advisory lock 7340010).

## Dataset document events

- `eurus.dataset.document.uploaded.v1` carries `attempt`: 1 for a new document, +1 on every retry (a re-upload of a failed document, or the stuck-document sweeper).
- Ingestion answers with `eurus.ingestion.document.indexed.v1` or `.failed.v1`, carrying the **same** `attempt`.
- The dataset module applies an answer only if the document is still `indexing` and on that attempt. An `indexed` answer for a deleted document makes the dataset module publish `eurus.dataset.document.deleted.v1` again, so ingestion removes the chunks it has just written.

## Conversation events

Published by the conversation module (step 4). No consumer exists yet; analytics (step 22) and the audit log (step 20) will read them.

- **Thin, never content (rule R13).** No question text, answer text, title or feedback comment ever appears in an event. Every schema sets `additionalProperties: false`, so adding a text field fails the contract test.
- `eurus.conversation.message.created.v1` fires when a message reaches its **final** state: a question when it is stored, an answer when it is finalized (`completed`, `failed`, `cancelled`) or abandoned (`failed`, `finishReason: lease_expired`, `errorCode: EUR-CHAT-5040`). An answer that is still being written has no event.
- `eurus.conversation.conversation.deleted.v1` has `reason: user` when the owner deletes (the conversation is hidden at once and removed after the tenant's delete window, with no second event) and `reason: retention` when the retention job removes an inactive one.
- `eurus.conversation.feedback.submitted.v1` covers set, change and withdraw (`withdrawn: true`, with `value` and `reasonCode` null).
- `eurus.conversation.settings.updated.v1` lists the changed fields and the new values; `updatedBy` is the admin's user id.
- The Stop signal is **not** an event: it is a PostgreSQL `NOTIFY` on channel `eurus_turn_cancel` with `{orgKey, conversationId, messageId}`, sent when the Stop request commits. The `cancel_requested_at` column is the record, and the heartbeat reply repeats it, so a listener that misses a NOTIFY still stops within one heartbeat.
