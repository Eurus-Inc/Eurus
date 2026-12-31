# Spec slice: orchestrator

**App:** `apps/ai` · **MBD service:** `eurus-orchestrator-service` · **Source:** MBD §6.14, §11, §13, §17.5, §21.13,
§21.14.1 · **Steps:** 9, 14 · **Decisions:** 0020 (entry points), 0021 (step 9)

One turn engine with several entry points: a question in, a grounded answer with citations out, streamed or returned
whole. Step 9 builds the first grounded answer in pieces 9.0 to 9.6; the entry layer (decision 0020) is already built.

## API prefixes owned

- `/api/v1/chat`

## In scope

**Entry layer (built, decision 0020):**
- One front door (`start_turn`, `run_turn`) for every surface. Surfaces are a closed list with their audience, attended
  flag, deliveries, busy rule and availability. Built now: `web`, `api`, `messaging` (scaffolding), `eval`.
- The surface comes from the token's `eurus.ctx` claim, the channel binding, or the caller's code; never from a body.
- A turn policy is resolved by code. General knowledge is off and there are no tools.
- An in-memory event log per turn, read by three deliveries: SSE, channel messages, result.
- Limits: 64 turns per server, 32 per organization, 3 per person, 5 queued per session.
- Reconnect (600 s, 256 finished turns, at most 64 of one organization's) and Stop, owner only. Exactly one terminal
  event per turn.
- Shutdown: queued turns end with 503, running turns are stopped and get 10 s to end their logs, before the database
  closes.

**Step 9, by piece (decision 0021):**
- **9.0 Contract (this slice):**
  - the stream events and their data;
  - the JSON result and `GET /turns/{turnId}`;
  - `eurus.chat.turn.completed.v1`;
  - the EUR-CHAT codes;
  - the store-contract additions;
  - the shared example turns;
  - the "what the model sees" section.
- **9.1 Turn ledger and trace:**
  - one `TurnLedger` per turn: the source catalogue, budget and deadlines, endings, usage;
  - the `chat_turns` trace (no text), `GET /turns/{turnId}`, the `turn.completed` event and the trace sweeps;
  - the entry layer catches up with the contract: `protocol`, `traceId` and `replayed` on `turn.started`, the
    `X-Eurus-Protocol` header, `answerStatus` null (not "cancelled") on a Stop, the Idempotency-Key checked as a UUIDv7
    within 24 h (400 EUR-API-0400), and a replayed turn's frames sent without text or ids.
- **9.2 Sources and prompt:**
  - `retrieve()` with a 1.2 s budget, plus `neighbours()`;
  - merge neighbouring chunks without the repeated overlap; one neighbour on each side; 8,000-token budget; number
    only what fits;
  - the MBD prompt texts word for word, with the trailing reminder (D-O6);
  - tags disarmed and control tokens removed;
  - a frozen-prompt test and a `prompt_hash`.
- **9.3 Release pipeline:**
  - no model call when nothing relevant was found;
  - a 32-character hold for the `[[NO_ANSWER]]` marker, and `retract` for a late one;
  - the streaming citation filter (no renumbering; invalid markers removed and counted; nothing inside code);
  - links not found in any source removed.
- **9.4 Turn runner:**
  - `begin` (before the response opens, so its refusals are plain problem+json), the writer token, heartbeat every
    15 s and finalize once, with the conversation store;
  - Stop as a flag checked between steps, never a cancel of a save in flight; the heartbeat stopped before finalize;
    the terminal event taken from finalize's reply;
  - ids derived from the organization, the person and the retry key;
  - the model gateway's stream; the deadlines; usage on Stop.
  - It replaces the placeholder runner.
- **9.5 Stop across servers:** LISTEN/NOTIFY plus the heartbeat reply; a Stop that arrives before its turn is held.
- **9.6 Hardening:**
  - every ending and limit;
  - errors as messages;
  - nothing retried after the first released text;
  - a stalled-stream watchdog;
  - text so far on every heartbeat;
  - the "lost" sweep;
  - fault-injection tests.

## Out of scope (deferred)

- New conversations and assistants from this route (step 13).
- History, rewrite, intent, clarify, regenerate, edit and feedback (step 14).
- Guards (15); groundedness checks and verifiers (16).
- Images, visuals, the playground, `showSources`.
- A shared event log for several AI servers (resume stays in one server's memory, 600 s).
- Real channel adapters (30), Teams (25), the widget (24).

## The client contract (protocol 1)

In `contracts/openapi/ai.yaml`. Example turns, checked by tests, are in `contracts/conformance/chat-turn.json`.

| Route | Action | Notes |
|---|---|---|
| `POST /api/v1/chat/conversations/{conversationId}/turns` | `chat.turn.create` | `Idempotency-Key` required; `Accept: text/event-stream` (all surfaces) or `application/json` (`api` only) |
| `GET /api/v1/chat/turns/{turnId}` | `chat.turn.read` | How the turn ended (trace) plus the stored answer; piece 9.1 |
| `GET /api/v1/chat/turns/{turnId}/events` | `chat.turn.read` | `Last-Event-ID: <turnId>:<seq>`; 404 once gone, then read the turn |
| `POST /api/v1/chat/turns/{turnId}:cancel` | `chat.turn.cancel` | 202 `{turnId, status}` |

**Events:**

| Event | Data | When |
|---|---|---|
| `turn.started` | turn and message ids, `surface`, `protocol: 1`, `traceId`, `replayed` | first |
| `status` | `stage` (retrieving, generating), `label` | each stage change |
| `delta` | `text` | released answer text |
| `citation` | marker, source ids, version, title, pages, section, snippet, score, `indexedAt` | the first time a marker is released |
| `retract` | `reason: no_answer`, `replacementText` | a late "I don't know" |
| `turn.completed` | statuses, `stopCause`, counts, usage, latency, `persistence`, `retryAfterSeconds?`, `textSha256`, `textLength`, `replayed` | last, on success, no-answer, refusal, Stop or a deleted conversation |
| `error` | the problem object plus `turnId`, `persistence`, `retryAfterSeconds?`, `stopCause` | last, on failure |

**Rules:**
- **Refusals** happen before the stream opens, as plain problem+json with a real status.
- **Endings:** exactly one terminal event, sent only after the save was settled, then a clean close.
- **Save outcome:** `persistence` is `saved`, `unconfirmed` (we gave up; `retryAfterSeconds`, present only then, says
  when the conversation is free), `superseded` (someone else ended the answer; nothing of this turn was saved) or
  `none` (nothing was begun: the turn ended before `begin`, or the surface keeps no conversation).
- **Text checks:** `textSha256` is over exactly the text sent to the store (cleaned before release); `textLength`
  counts Unicode code points.
- **A finished turn asked again** gets `turn.started` and `turn.completed` with `replayed: true`, no text and no
  `id:` lines (a cut-off replay is asked again, never resumed). JSON callers get the stored result.
- **Clients:**
  - read the stream with fetch (the bearer token, and an event named `error`);
  - reconnect on a gap in `seq` or on a close before the terminal event;
  - ignore unknown events.
- **The protocol number** is fixed for a turn's whole life. Additive changes keep protocol 1; a breaking change is a
  new protocol.

## The store contract (additions to step 4, decision 0021)

In `contracts/openapi/control.yaml`. Built in a small control-plane pull request before piece 9.4 (L14).

- **Writer token (L1).**
  - The writer makes a 43-character token, HMAC-SHA256 of the organization and the answer id with a secret of its own
    process, and sends it in `begin`.
  - The store keeps only its SHA-256, from the first `begin`. Heartbeat and finalize must present it.
  - The token is not part of `begin`'s request fingerprint, and a replay never replaces it; the reply's
    `writerMatches` tells a second writer it does not own the answer (it then never renews or finalizes).
  - A wrong token gets the same 409 as a lost lease.
- **Heartbeat (L2, L3, L7).**
  - Every 15 s; the lease is 60 s; each call gets 5 s.
  - The writer counts from when it sent the last renewal that succeeded, gives up 10 s before the lease could end, and
    stops renewing at the turn's hard limit (180 s).
  - The body may carry `textSoFar`; the sweeper keeps it on a failed answer.
  - Replies:
    - 404: the conversation is gone; stop at once and finalize nothing.
    - 409 EUR-CHAT-4095: the lease is lost; stop writing.
  - Lease checks use `clock_timestamp()`; a heartbeat never shortens a lease, and an older `beat` changes nothing.
- **Finalize.**
  - Retried with the same body on an unclear failure.
  - When the body itself is refused, one fallback `failed` with EUR-CHAT-5033 (the client gets `error` 5033, `saved`).
  - 404: `conversation_deleted`, `superseded`. 401 (the person's token expired): `unconfirmed`.
  - Text without NUL or lone surrogates.
- **Read-time expiry (L6):** an answer still `streaming` with an expired lease reads as failed (`lease_expired`) at once.
- **A1:** `begin`'s reply carries the conversation's datasets, mode and status.
- **A2:** citations gain `contextId`, `documentVersion`, `pages`, `section`, `score`, `indexedAt`, `uri` and
  `sourceType`; the writer stores the streamed citation without its null fields.
- **A3:** `finishReason` also allows `truncated`, `refusal` and `content_filter`, in finalize, the message and the
  `eurus.conversation.message.created.v1` event.
- **Answer metadata** gains `stopCause`, `protocol` and `usage.estimated`.

## Data owned

- `chat_deliveries` (built, decision 0020): the delivery ledger for messaging replies.
- `chat_turns` (piece 9.1): one row per turn, no text.
  - Ids: turn, retry key, owner, conversation, message ids, variant.
  - How it ended: status (running, completed, failed, cancelled, lost), answer status, finish reason, no-answer
    reason, stop cause, error code, persistence, surface, protocol.
  - What it used: datasets, retrieval query id, best score, the source catalogue (ids and numbers only), cited markers,
    invalid markers, model class, deployment, usage, prompt versions and `prompt_hash`, stage timings, first-token and
    total time.
  - Kept 90 days; removed when the conversation is deleted.

## Events published and consumed

- **Published:** `eurus.chat.turn.completed.v1` (ids, statuses, counts, timings; never text), in the same transaction
  as the trace update.
- **Consumed:** `eurus.conversation.conversation.deleted.v1` (removes that conversation's trace rows).

## Settings

`EURUS_ORCHESTRATOR_*` in `apps/ai/eurus_ai/modules/orchestrator/settings.py`.

- **Built:** `MAX_CONCURRENT_TURNS_PER_POD` (64), `MAX_TURNS_PER_TENANT` (32), `MAX_TURNS_PER_USER` (3),
  `MAX_QUEUED_PER_SESSION` (5), `TURN_HARD_TIMEOUT_SEC` (180), `SSE_HEARTBEAT_SEC` (15), `SSE_RESUME_TTL_SEC` (600),
  `RETAINED_TURNS` (256), `RETAINED_TURNS_PER_TENANT` (64), `SHUTDOWN_WAIT_SEC` (10), `DELIVERY_MAX_ATTEMPTS` (3),
  `DELIVERY_RETRY_BASE_SEC` (30), `DELIVERY_MAX_WAIT_SEC` (300), `DELIVERY_SEND_TIMEOUT_SEC` (30),
  `DELIVERY_STALE_AFTER_SEC` (86,400), `DELIVERY_RETENTION_DAYS` (7), `DELIVERY_SWEEP_INTERVAL_S` (3,600).
- **Added by step 9:** `TIMEOUT_TURN_SETUP_MS` (500), `TIMEOUT_RETRIEVE_MS` (1,200), `TIMEOUT_FIRST_TOKEN_MS`
  (8,000), `INTER_TOKEN_TIMEOUT_SEC` (20), `TIMEOUT_TURN_MAX_MS` (60,000), `TIMEOUT_PERSIST_MS` (1,500),
  `LEASE_HEARTBEAT_S` (15), `TOKEN_MIN_REMAINING_S` (90), `CONTEXT_BUDGET_TOKENS` (8,000), `CONTEXT_EXPANSION`
  (neighbors), `TOP_K` (8), `MAX_OUTPUT_TOKENS` (1,024), `ANSWER_MODEL_CLASS` (chat.standard),
  `NO_ANSWER_HOLD_CHARS` (32), `TRACE_RETENTION_DAYS` (90).
- **The api role's shutdown grace** becomes 90 s (D-9n).

## Errors

EUR-CHAT-4001, 4002 (question), 4031 (surface), 4041 (not found or gone), 4091 (busy), 4291, 4293, 4294 (limits),
4292 (budget), 5030 (answering not built), 5031 (conversation store unreachable), 5032 (sources unavailable), 5033
(answer could not be saved), 5040 (lease lost or time limit), 5041 (no model could answer). The model's own EUR-LLM code
goes only to the trace and the log. A refusal or content filter is a completed `refused` answer, not an error.

## Acceptance checks

**Entry layer (decision 0020, with the independent review's fixes):**
- Stop ends a running turn as cancelled, even one that has not started running yet. A `Last-Event-ID` that is not
  ours, or ahead of the log, means "from the start".
- One busy organization cannot push another organization's finished turns out of the reconnect window.
- The busy rule of a conversation is per person until the conversation store checks ownership (piece 9.4).
- Messaging: a part given up ends the rest of its reply at once (also after a restart); a platform asking for a wait
  longer than 5 minutes gets the part given up; a send with no answer in 30 s is an uncertain failure; a message the
  platform delivers twice is answered once; a too-long message is told so; one account that fails to start does not
  stop the others; recovery never sends a reply recorded after the process started.

**Step 9:**

- Every frame of every example turn matches its schema; every example stream has gap-free ids and one terminal event;
  `textSha256` matches the released text; the event example matches its event schema (`test_chat_contract.py`).
- Pieces 9.1 to 9.4 check their real output against the same schemas. The list of required fields the entry layer does
  not send yet only shrinks (`test_orchestrator_entry.py`).
- After 9.6, every ending in the step 9 design (section 26) has a test, plus:
  - the conversation deleted mid-answer;
  - a lost lease;
  - an unconfirmed save;
  - a Stop racing the save (the completed answer wins);
  - a replayed finished turn without text;
  - NUL characters in a source.
