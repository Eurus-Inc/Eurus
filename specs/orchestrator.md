# Spec slice: orchestrator

**App:** `apps/ai` · **MBD service:** `eurus-orchestrator-service` · **Source:** MBD §6.14, §17.5 · **Steps:** 9, 14

Conversational turn pipeline, SSE streaming, intent, clarification, answer generation.

> Partly sliced. The **entry layer** below is built (decision 0020). The answer pipeline (step 9 pieces 9.1 to 9.6:
> trace table, retrieval and sources, the grounded prompt, the release pipeline, the conversation store calls) is
> designed in the notes vault (`steps/Step 9 Design.md`) and sliced here once its decisions D-9a to D-9v are answered.

## API prefixes owned

- `/api/v1/chat`

## In scope (entry layer, decision 0020)

- One front door (`start_turn`, `run_turn`) for every surface; surfaces as a closed list with their audience, attended
  flag, deliveries, busy rule and availability. Built: `web`, `api`, `messaging` (scaffolding), `eval`.
- The surface from the token's `eurus.ctx` claim (HTTP), the channel binding (messaging) or the caller's code (in
  process); never from a body.
- A turn policy resolved by code from the surface and the roles; general knowledge off, no tools.
- An in-memory event log per turn; three deliveries reading it: SSE (MBD §17.5.7 format), whole messages through a
  channel adapter, a result object.
- Limits: 64 live turns per process, 32 per organization, 3 per person, 5 queued per session; busy rule reject / queue / none; idempotency
  retries join the running turn; a hard timeout of 180 s; exactly one terminal event per turn.
- Reconnect (600 s, 256 finished turns, at most 64 of one organization's) and Stop, owner only.
- Shutdown: queued turns end with 503, running turns are stopped and get 10 s to end their logs, before the database
  closes.
- Messaging: adapter interface, hub with routing identity first, Markdown-safe splitting, the delivery ledger with
  retries, ordered parts, recovery at start-up and retention; an in-memory loopback adapter.
- A placeholder runner that ends every turn with EUR-CHAT-5030.

## Out of scope (deferred)

- The answer pipeline (step 9 pieces 9.1 to 9.6), `GET /api/v1/chat/turns/{turnId}`, the `chat_turns` trace table,
  the `turn.completed` event, Stop across processes (LISTEN/NOTIFY).
- History, rewrite, intent, clarification, regenerate, feedback (step 14); guards (15); evaluation runs (16).
- Real channel adapters, signed webhooks, opt-out, consent, channel identity linking (step 30); Teams (25); widget (24);
  playground (13); external page (17); workflow and schedule surfaces (26, 27).
- A shared event log for more than one api replica; periodic redelivery (recovery runs at start-up only).

## Endpoints

In `contracts/openapi/ai.yaml`:

| Route | Action | Notes |
|---|---|---|
| `POST /api/v1/chat/conversations/{conversationId}/turns` | `chat.turn.create` | `Idempotency-Key` required; `Accept: text/event-stream` (all) or `application/json` (`api` only) |
| `GET /api/v1/chat/turns/{turnId}/events` | `chat.turn.read` | `Last-Event-ID: <turnId>:<seq>` |
| `POST /api/v1/chat/turns/{turnId}:cancel` | `chat.turn.cancel` | 202 `{turnId, status}` |

Actions are for every tenant role except Auditor. Errors: EUR-CHAT-4001, 4002, 4031, 4041, 4091, 4291, 4293, 4294, 5030,
5040; EUR-API-0400, 0415, 0422, 0503, 0500.

## Data owned

- `chat_deliveries` (tenant schema): the delivery ledger, one row per reply part; text cleared once delivered or
  abandoned; delivered and abandoned rows deleted after 7 days (`orchestrator.delivery_retention`, hourly).

## Events published and consumed

- None yet (`eurus.chat.turn.completed.v1` arrives with the trace, piece 9.1).

## Settings

`EURUS_ORCHESTRATOR_*`, in `apps/ai/eurus_ai/modules/orchestrator/settings.py`: `MAX_CONCURRENT_TURNS_PER_POD` (64),
`MAX_TURNS_PER_TENANT` (32),
`MAX_TURNS_PER_USER` (3), `MAX_QUEUED_PER_SESSION` (5), `TURN_HARD_TIMEOUT_SEC` (180), `SSE_HEARTBEAT_SEC` (15),
`SSE_RESUME_TTL_SEC` (600), `RETAINED_TURNS` (256), `RETAINED_TURNS_PER_TENANT` (64), `SHUTDOWN_WAIT_SEC` (10),
`DELIVERY_MAX_ATTEMPTS` (3), `DELIVERY_RETRY_BASE_SEC` (30), `DELIVERY_MAX_WAIT_SEC` (300),
`DELIVERY_SEND_TIMEOUT_SEC` (30),
`DELIVERY_STALE_AFTER_SEC` (86,400), `DELIVERY_RETENTION_DAYS` (7), `DELIVERY_SWEEP_INTERVAL_S` (3,600).

## Acceptance checks

- A token's channel decides the surface; a body cannot; an unbuilt or unknown surface is 403 EUR-CHAT-4031.
- A stream starts with `retry: 3000`, numbers events from 1 without gaps and ends with exactly one terminal event.
- A second question in a busy conversation is 409 with the running turn's id; a retry with the same key joins it.
- A person's fourth running answer is 429; an organization's 33rd is 429 while other organizations are still served;
  the process's 65th is 503; a shutting-down process takes no new turns.
- The same conversation id, retry key and person id in two organizations never meet; a channel account belongs to
  one organization.
- Reconnect returns only the events after `Last-Event-ID`; Stop ends a running turn as cancelled, even one that has
  not started running yet; another person gets 404 for both. A `Last-Event-ID` that is not ours, or ahead of the log,
  means "from the start".
- One busy organization cannot push another organization's finished turns out of the reconnect window.
- The busy rule of a conversation is per person until the conversation store checks ownership (piece 9.4).
- Messaging: a part given up ends the rest of its reply at once (also after a restart); a platform asking for a wait
  longer than 5 minutes gets the part given up; a send with no answer in 30 s is an uncertain failure; a message the
  platform delivers twice is answered once; a too-long message is told so; one account that fails to start does not
  stop the others; recovery never sends a reply recorded after the process started.
- A crash, a forgotten end or the hard timeout still ends the turn with an `error` event.
- On a channel: an unregistered account's message is dropped; messages in one chat are answered in order; a full
  queue gets one notice; long answers arrive as ordered parts within the channel's limit with their formatting intact;
  an uncertain failure is retried with a duplicate note, a final refusal is not retried and holds back later parts;
  owed parts are sent after a restart, a day-old one is abandoned; delivered text is cleared.
