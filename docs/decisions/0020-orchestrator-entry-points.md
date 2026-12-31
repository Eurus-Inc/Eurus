# 0020. Orchestrator entry points: many surfaces, one front door, a policy chosen by code
Status: accepted · Date: 2026-12-31 · Departs from MBD §17.5.7 and §6.14 (turn state in Redis: kept in process memory),
and builds part of step 9 before its design decisions D-9a to D-9v are answered

## Context
The product now has three products on one engine: customer chat (website, signed-in customers, messaging channels),
the employee assistant (web app, Teams, later a browser extension) and workflows (agent steps, triggers, schedules).
Questions will reach the orchestrator from many places. On 2026-12-31 the owner asked to build the entry points first,
"multiple entry points" behind one engine, with messaging scaffolding included, and to reuse proven code where it
stands alone while adapting it to our tenants, database and model rules.

## Decision
- **One front door.** Every entry point turns its input into a `TurnRequest`, names a `Caller`, and calls
  `start_turn` (or `run_turn` for callers that want the result). The front door checks, in order: the surface is
  built, the process is not shutting down, the question (EUR-CHAT-4001/4002), an idempotency retry joins the running
  turn (EUR-API-0422 for the same key with another question), the policy, then the registry's limits.
- **Surfaces are a closed list in code** (`web`, `api`, `playground`, `external`, `widget`, `teams`, `messaging`,
  `desk_helper`, `workflow`, `schedule`, `eval`), each with its audience, whether a person is watching, its
  deliveries, its busy rule and whether it is built. Built now: `web`, `api`, `messaging` (scaffolding), `eval`. The
  others are refused with 403 EUR-CHAT-4031 naming their step.
- **The surface never comes from the body.** HTTP: the token's `eurus.ctx` claim (default `api`); only `web`, `api`,
  `playground`, `external` and `widget` may use the chat route. Messaging: the channel binding our code registered.
  In process: the caller's code.
- **A turn policy resolved by code** from the surface and the roles: audience (an `ExternalUser` is a customer on any
  surface), attended, delivery, busy rule, general knowledge (off for everyone now; never for a customer), tools (none),
  persist (not for evaluation), the retrieval origin and the hard timeout. The model never sees or changes it.
- **Three deliveries read one event log.** The runner writes a turn's events to an in-memory log; the stream (SSE,
  MBD §17.5.7 format), the message delivery (channels) and the result (JSON or `run_turn`) are readers of it. A
  slow or departed reader never slows the turn.
- **Busy rule per session:** reject (409 EUR-CHAT-4091 with `activeTurnId`) for web and API, queue (first in, first
  out, at most 5, else 429 EUR-CHAT-4293) for messaging, none for evaluation. Limits: 3 running turns per person
  (429 EUR-CHAT-4291), 32 running or queued per organization (429 EUR-CHAT-4294), 64 per process (503). The conversation store's one-answer lock stays the authority once
  `begin` is wired (piece 9.4).
- **Every turn ends with exactly one terminal event**, whatever happens: an answer, Stop (`finishReason: cancelled`),
  the hard timeout (EUR-CHAT-5040, 180 s), a crash (EUR-API-0500). Counts are given back in a `finally`.
- **HTTP routes:** `POST /api/v1/chat/conversations/{id}/turns` (SSE, or JSON for `api` when asked by `Accept`),
  `GET /api/v1/chat/turns/{id}/events` (reconnect with `Last-Event-ID`, 600 s, 256 finished turns), `POST
  /api/v1/chat/turns/{id}:cancel`. Owner only; anyone else gets 404. Actions `chat.turn.create/read/cancel` for every
  tenant role except Auditor.
- **A placeholder runner** until the answer pipeline exists: it starts the turn and ends it with EUR-CHAT-5030
  "Answering is not available on this server yet". No invented answer.
- **Many organizations, one process.** Every in-memory key carries the organization: sessions, retry keys, the
  per-person counts and the owner check of reconnect and Stop. The same conversation id, retry key and person id in
  two organizations are two unrelated turns. One organization may hold at most half the process's turn slots, so a
  busy organization cannot leave the others with 503s. Delivery rows live in each organization's own schema.
- **Messaging scaffolding:** a channel adapter interface (connect, disconnect, send with a classified result); the
  hub drops a message for an unregistered account (never a default organization) and refuses to bind an account that
  already belongs to another organization; one session per chat (per person in
  a group); answers split for the channel without breaking Markdown (code fences closed and reopened, inline code
  and links never cut, tables moved whole or with their header repeated, "(1/3)" markers); a delivery ledger
  (`chat_deliveries`, one row per part, written before the send) with retries (3 attempts, 30 s then 120 s, or the
  platform's own wait up to 5 minutes; each send bounded to 30 s), a "may be a duplicate" note after an uncertain
  failure, no retry after a final refusal, parts strictly in order (a part given up ends the rest of its reply), recovery of owed parts at start-up, abandonment after a day, text cleared once delivered and rows
  deleted after 7 days. An in-memory loopback adapter stands in for a real channel until step 30.

## Consequences
- Later steps fill one place each: step 9 replaces the runner; step 13 sets general knowledge and the persona per
  assistant; steps 17, 24 and 25 switch their surface on; step 30 adds real adapters and the bindings; steps 26 and 27
  add tools and unattended runs to the policy.
- Live turns are in one process's memory: a reconnect after a restart, or on another process, gets 404 and reads the
  stored answer. A second api replica needs a shared log (decision for later, as D-9i).
- Open for step 30: a messaging sender has no token, so its turn's tenant comes from the binding, not `eurus.tid`. The
  binding is made by our code from the organization's channel settings (a job context with no roles). This is the
  only entry point where the tenant does not come from a token, and it must stay that way.
- Not built here: the turn trace table, `GET /turns/{id}`, the conversation store calls, Stop across processes, opt-out
  and consent on channels, and a periodic redelivery (recovery runs at start-up only).
