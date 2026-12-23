# 0014. Conversation store: lock and retry records in PostgreSQL, delete windows, kept edits
Status: accepted · Date: 2026-12-23 · Departs from MBD §17.5.3 and §28 (Redis turn lock and idempotency), FR-CHAT-011, §17.7.2

## Context
Step 4 builds the conversation store (MBD §6.5, §17.4–§17.7). The MBD puts the "one answer at a time" lock and the
`clientTurnId` idempotency keys in Redis, keeps chat history in a MongoDB-compatible store (already replaced by
PostgreSQL in decision 0003), and contradicts itself in three places: delete (§17.4.2 L4: purge after 30 days;
FR-CHAT-011: hard delete within 24 hours), the meaning of `EUR-CHAT-4093` and `EUR-CHAT-4094` (§17.7.2 against the
§28 registry), and the number of answer variants. The owner reviewed the step 4 design in two rounds on 2026-12-23.

## Decision
- **Turn lock and retry records live in PostgreSQL, inside the conversation store.** The answer row is written before
  the model starts and is the lock: a partial unique index allows one `streaming` answer per conversation. It holds a
  60 s lease renewed by heartbeat; an expired lease is taken over by the next request or by a sweeper. Retry records are
  a `turn_requests` table keyed by (owner, client request id) with a hash of the request. Reason: the question, the
  answer row, the lock, the retry record and the outbox event commit in ONE transaction, so there is no gap between
  "lock taken" and "turn saved"; our Redis (128 MB, `allkeys-lru`) can evict any key, which would let two answers
  through or duplicate a turn. Redis stays for caches and rate limits. Revisit above a few hundred turn requests a
  second per database, by putting Redis in front as a fast "busy" check with PostgreSQL still the truth.
- **Stop without Redis:** a `cancel_requested_at` column (the record), `NOTIFY eurus_turn_cancel` (the fast path) and
  the heartbeat reply (the backstop).
- **Delete windows:** delete hides at once; the tenant admin chooses when rows are removed: 24 hours, 7 days, 30 days
  (default) or 90 days. Both MBD rules become options. The removal date is fixed at delete time. An hourly job purges.
  Retention removes conversations inactive for 90 days by default (tenant setting).
- **Variants:** at most **3** answers per turn (owner: 3, not the MBD's 5), shared by Retry and Regenerate. A new
  variant becomes selected only when it completes, so a failed retry never hides a good answer (MBD: at creation).
- **Edit:** last question only for now, but every turn stores its parent turn, so editing any earlier question later
  needs no data migration. The edited question and its answers are kept and viewable as earlier versions, read-only,
  and left out of what the model sees.
- **Error codes:** follow the §28 registry for 4093 (invalid target; "not the latest message" is one) and 4094 (live
  agent). New: `EUR-CHAT-4095` (no longer being written), `4096` (variant limit), `4097` (turn limit),
  `EUR-CHAT-5040` (abandoned answer). A reused request id with a different body is `EUR-API-0422`.
- **Owner-only reads** in the pilot; admin read-all arrives with the audit log (step 20).
- **Internal routes use the user's token in the pilot** (D-4x), blocked at the edge; a service identity at step 9.
- **Smaller answers to the design questions:** questions 4,000 characters by default (tenant 100–32,000), session
  numbers stamped now (D-4r), provisional title from the first 60 characters (D-4s), `message.created` on the final
  state (D-4v), questions stored `completed` at once (D-4w), a fixed feedback reason list (D-4y), purge job in step 4
  (D-4aa), the tenant admin picks the window (D-4ab), a window change does not move existing dates (D-4ac), earlier
  edit versions are view-only (D-4ad).

- **After the independent review (owner, 2026-12-23):** retention removes inactive conversations at once, with no undo
  window; the purge covers suspended organisations too; a conversation id that belongs to another user gets 404 (never
  "already in use"); the internal-route risk (a user could also keep their own chat locked by heartbeating) is accepted
  until step 9 with `/internal/` blocked at the edge; while a regenerated answer is written, history keeps showing the
  previous one.

## Consequences
One system holds all chat state, and the rules that matter are database constraints. A turn request costs a few
milliseconds more than a Redis check, which is invisible next to model time. The internal routes are a known pilot risk
until step 9. Raising the variant limit later means changing one constant and one CHECK constraint.

## Alternatives considered
- **Redis lock and idempotency keys (MBD):** faster per check, but a separate system that can lose keys and cannot share
  a transaction with the history; it would need reconciliation code and a durable, highly available Redis.
- **Hard delete within 24 hours only (FR-CHAT-011):** no recovery window at all; kept as one of the choices instead.
- **A tree of messages with editing anywhere now:** more UI and read complexity for the pilot; the parent link keeps
  the door open.
