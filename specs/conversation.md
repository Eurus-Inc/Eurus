# Spec slice: conversation

**App:** `apps/control` · **MBD service:** `eurus-conversation-service` · **Source:** MBD §6.5, §17.4–§17.7, §28 · **Step:** 4
**Decisions:** [0014](../docs/decisions/0014-conversation-store.md) (departures from the MBD and the owner's answers)

The chat-history store. It keeps conversations, turns (one question and its answers), messages and thumbs feedback, and
it owns the turn lock and the retry records that the MBD puts in Redis. It calls no model and streams nothing: the
orchestrator (step 9) writes into it through the internal routes, and until then the tests play the orchestrator.

## API prefixes owned
- `/api/v1/conversations`, `/api/v1/feedback`, `/api/v1/conversation-settings`
- `/internal/v1` (orchestrator-facing; see "Pilot risk")

## Endpoints
Full shapes: `contracts/openapi/control.yaml`. Every user route acts on the **caller's own** conversations.

| Method | Path | Who | Result |
|---|---|---|---|
| POST | `/api/v1/conversations` | chat users | `{id?, title?, datasetIds?, mode?}` → 201; the same id again from the same user → 200; another user's id → 404 |
| GET | `/api/v1/conversations` | chat users | own conversations, newest activity first, cursor paging |
| GET | `/api/v1/conversations/{id}` | chat users | one conversation |
| PATCH | `/api/v1/conversations/{id}` | chat users | rename `{title}`; `titleSource` becomes `user` |
| DELETE | `/api/v1/conversations/{id}` | chat users | 200 `{id, purgeAt}`; hidden at once, removed when the delete window ends |
| GET | `/api/v1/conversations/{id}/messages` | chat users | history (`limit`, `cursor`, `order=asc\|desc`, `includeVariants=true\|false`) |
| GET | `/api/v1/conversations/{id}/messages/{messageId}` | chat users | one message |
| PATCH | `/api/v1/conversations/{id}/messages/{messageId}` | chat users | `{selected: true}`: show an earlier completed variant |
| GET | `/api/v1/conversations/{id}/turns/{turnId}/versions` | chat users | every version of an edited question |
| GET | `/api/v1/feedback/reasons` | chat users | the reason list |
| PUT / DELETE | `/api/v1/feedback/messages/{messageId}` | chat users | set/replace or withdraw thumbs feedback |
| GET / PUT | `/api/v1/conversation-settings` | every member / OrgAdmin, Admin | delete window, retention, question limit |
| POST | `/internal/v1/turns/begin` | chat users (pilot) | start a turn: `ask`, `regenerate` (also Retry) or `edit` |
| POST | `/internal/v1/messages/{id}/heartbeat` | chat users (pilot) | renew the lease; reply says whether Stop was requested |
| POST | `/internal/v1/messages/{id}/request-cancel` | chat users (pilot) | Stop |
| PATCH | `/internal/v1/messages/{id}` | chat users (pilot) | finalize an answer |

"Chat users" = every tenant role except `Auditor` (`conversation.use`, `conversation.internal`).
The MBD writes `turns:begin`; plain path segments are used because the router reads a colon as a parameter.

## Rules (each has a test)
- **R1** A question, once accepted, is stored even if the answer fails.
- **R2** No request is applied twice. A turn request carries `clientRequestId`; the same body replays the first result (200, `replayed: true`, current state), a different body gives 422 `EUR-API-0422`. A retried finalize with the same content replays.
- **R3** `seq` and `turn_no` are unique per conversation, gap-free, never reused (counters on the conversation row, plus unique indexes).
- **R4** Owner only. Any other user, in this tenant or another, and any unknown id get 404 `EUR-CHAT-4041`, never 403.
- **R5** A finished answer is never overwritten (finalize only from `streaming`).
- **R6** Delete hides the conversation at once for everyone, including the owner.
- **R7** Every field has a size limit, repeated as a database CHECK.
- **R8** No prompts, model internals or retrieved text on messages: `answerMeta` and citations accept only listed fields.
- **R9** At most one answer per conversation is being written: a second turn request gets 409 `EUR-CHAT-4091` with `activeTurnId` and `activeMessageId`. The partial unique index `messages_one_active` is the lock.
- **R10** An answer has a 60 s lease (heartbeat every 20 s). An expired lease is taken over by the next turn request, or by the sweeper within a minute: the answer becomes `failed`, `finishReason: lease_expired`, `errorCode: EUR-CHAT-5040`.
- **R11** A writer whose lease ran out can no longer heartbeat or finalize (409 `EUR-CHAT-4095`), even before a takeover.
- **R12** Every turn records its parent turn, so "edit any earlier question" can come later without a data migration.
- **R13** Events carry ids, statuses and numbers, never text.
- **R14** An edit never loses anything: the earlier question and its answers stay stored with their feedback, viewable through the versions route, read-only, and left out of what the model sees.

## Behaviour
- **begin, one transaction, in this order:** check the question against the tenant limit (`EUR-CHAT-4002`; empty is `EUR-CHAT-4001`); claim `clientRequestId` (a duplicate waits on the key, then replays); create the conversation when `conversationId` is `"new"` (provisional title: first 60 characters of the question); lock the conversation row and hand out numbers in one `UPDATE` (owner check, `status = 'open'`, else 404 or 409 `EUR-CHAT-4092`); take over expired leases; refuse if an answer is still being written; then:
  - **ask:** new turn (parent = latest current turn), question stored `completed`, answer placeholder `streaming` with a lease. Past 500 turns: 409 `EUR-CHAT-4097`.
  - **regenerate / Retry:** target must be an answer of the latest current question; at most **3** variants per turn (409 `EUR-CHAT-4096`); the new variant joins that turn.
  - **edit:** target must be the latest current question; the old turn is marked superseded (rows kept, left out of context); the new turn has the same parent and the next `version_no`. Each version counts as a turn.
  - any other target: 409 `EUR-CHAT-4093`.
- **Variants:** a new variant becomes the selected one only when it **completes**; until then the previous selection stays. Failed and cancelled answers are kept, labelled, and left out of context. A completed earlier variant can be re-selected.
- **History:** current turns in order; per turn the question plus the selected answer, or the newest answer while none is selected; `includeVariants=true` returns all. An edited question carries `version: {no, count}`.
- **Stop:** `cancel_requested_at` is the record; `NOTIFY eurus_turn_cancel {orgKey, conversationId, messageId}` is sent when it commits; the heartbeat reply repeats it. Stop after the answer finished changes nothing. Delete also requests Stop.
- **Sessions (ADR-355):** a question after 15 idle minutes starts a new session; every turn stores its session and question number.
- **List order:** `last_activity_at`, newest first; it only moves forward.
- **Delete and purge:** `purge_at = now() + delete window` is fixed at delete time. An hourly job removes deleted conversations whose `purge_at` has passed and conversations inactive for `retention_days` (at once, with no undo window), in batches of 500, one tenant at a time, skipping a broken tenant. It covers suspended organisations too, so a removal date shown to a user holds.
- **History while regenerating:** while a new variant is being written, the history keeps showing the previously selected answer; the new one appears when it completes.
- **Settings:** one row per tenant; defaults when absent: delete window `30d` (choices `24h`, `7d`, `30d`, `90d`), retention 90 days (1–3650), question limit 4,000 characters (100–32,000). Changing the window does not move existing removal dates.
- **Feedback:** only on a completed answer of a current question (else 409 `EUR-CHAT-4093`); one per user per answer; PUT replaces; DELETE withdraws (204 even when none).

## Pilot risk
The internal routes accept the user's own token (decision D-4x), so a user could write a made-up answer into their own
conversation, or keep their own conversation locked by sending heartbeats for ever. It affects only that user and
analytics. The `/internal/` prefix must be blocked at the edge until step 9 moves these routes to a service identity.

## Data owned (schema `t_<orgKey>`)
`conversations`, `turns`, `messages`, `turn_requests`, `message_feedback`, `conversation_settings`. Definitions and the
rules they enforce are in `apps/control/src/modules/conversation/migrations.ts`.

## Events published
`eurus.conversation.conversation.created.v1`, `.conversation.updated.v1`, `.conversation.deleted.v1` (`reason: user | retention`),
`.message.created.v1` (a message reached its final state), `.feedback.submitted.v1` (never the comment),
`.settings.updated.v1`. Schemas in `contracts/events/`; notes in `contracts/events/README.md`. Consumes none.

## Limits
Question 4,000 characters by default (tenant 100–32,000); answer 64,000; citations 50 (snippet 500); `answerMeta` 64 KB;
title 120; variants per turn 3; turns per conversation 500; datasets per conversation 20; feedback comment 2,000;
lease 60 s; session gap 15 minutes; page size 25 by default, 100 at most.

## Out of scope (deferred)
Public turn endpoint and streaming, the `NOTIFY` listener, a public Stop route (9); history window, summaries, model
titles, query rewrite (14); `blocked` and `retracted` in use (15); groundedness and "answer details" (16, 20); admin
read-all with audit, legal hold, restore from the delete bin (20); live-agent mode and plain append (23); pin, title
search, close and reopen, star rating, quick chat, editing any earlier question, continuing from an earlier version.

## Acceptance checks
`apps/control/src/modules/conversation/conversation.test.ts` covers every rule above, plus: ten identical requests at
once make one turn; twenty concurrent asks on one conversation let one through; the lease takeover and the sweeper;
Stop with a real `NOTIFY` listener; three variants and the fourth refused; three edit versions and a follow-up under the
newest; feedback set, replace, withdraw; each delete window and a window change; purge and retention; the turn limit;
sessions; paging both ways; list order. `isolation.test.ts` probes the module across tenants with the same user id, and
`events.contract.test.ts` validates every published event and checks that no text leaks into one.
