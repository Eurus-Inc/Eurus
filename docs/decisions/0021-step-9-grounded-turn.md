# 0021. Step 9: the grounded turn, its contract and the answer lease
Status: accepted · Date: 2026-12-31 · Departs from MBD §6.14 (turn state in Redis: a `chat_turns` table and process
memory instead), §17.5.7 (adds `persistence`, `textSha256`, `protocol` and `replayed` to the events), §21.13.9 (service
identity: the user's token until step 12), and FR-CHAT-014 (a streamed no-answer marker instead of structured output)

## Context
Step 9 builds the first grounded answer on top of the entry layer (decision 0020). The step 9 design asked D-9a to D-9v.
The build plan asked D-P1 to D-P5, and the orchestrator studies asked D-B1, D-B2, D-O6, D-C3 and D-C4. A read of ten
reference projects on the turn contract and the answer lease (notes: "Step 9 Contract and Lease Research") added L1 to
L14 and T1. The entry-layer review added E1 to E3. On 2026-12-31 the owner accepted every lean.

## Decision
- **Pieces (D-P1 to D-P5):**
  - Step 9 is built as pieces 9.0 to 9.6, each with its own branch (`feature/ai-orchestrator-<piece>`, never "step"),
    pull request and review report.
  - Steps 14 and 27 are split the same way later.
- **Scope (D-9a):**
  - In: ask in an existing conversation, retrieval, context assembly, the grounded prompt, streamed citations, the
    no-answer rule, deadlines, error codes, the trace and the `turn.completed` event.
  - Out: everything in the spec's "deferred" list.
- **The ledger (D-B1, D-B2, D-O6, D-C4):**
  - One `TurnLedger` per turn.
  - Honest retrieval outcomes: a timeout is never "nothing found", and a partial search is recorded.
  - A short reminder at the end of the answer prompt.
  - Code checks after the answer (citations exist; links not in any source are removed).
  - A frozen-prompt test with a `prompt_hash`, and a "what the model sees" README section.
- **No-answer (D-9d, D-9e, D-9s):**
  - No model call when nothing relevant was found.
  - The `[[NO_ANSWER]]` marker with a 32-character hold, and a `retract` event for a late one.
  - The text is TXT-NOANS-001.
- **Sources and prompt (D-9k, D-9l, D-9r):**
  - The MBD's source tag, with the text unchanged except our own tag names.
  - Neighbouring chunks merged with one on each side, an 8,000-token budget and score order.
  - The MBD prompt texts word for word, as versioned constants.
- **Citations (D-9f):** a streaming filter. Numbers are kept, invalid markers removed and counted, nothing inside code.
- **Saving (D-9c, D-9g, D-9j, D-9n, D-C3):**
  - `begin` before spending anything; ids derived from the retry key.
  - Finalize once, retried within the lease.
  - The user's token calls the store until a service identity arrives before step 12.
  - A 90 s shutdown grace.
  - The text so far is sent on every heartbeat.
- **The lease (L1 to L4, L6, L8):**
  - A writer token, made from a per-process secret and the answer id, sent in `begin`, stored hashed, and required on
    heartbeat and finalize.
  - A deleted conversation stops the writer at once (`conversation_deleted`, nothing saved).
  - The 60 s lease is renewed every 15 s, 5 s per call. The writer counts from the send, gives up 10 s early and
    stops renewing at 180 s.
  - Expiry is strict.
  - An expired lease reads as failed at once.
  - A Stop after the model finished does not undo the completed answer.
- **The client contract (L5, L9 to L13, E3):**
  - Both terminal events carry `persistence` (saved, unconfirmed, superseded), and `retryAfterSeconds` when the
    conversation is still locked.
  - `turn.completed` carries `textSha256` and `textLength`, and the stop cause is recorded.
  - A finished turn asked again replays no text.
  - Protocol 1 on `turn.started`.
  - The MBD event name `error` stays, and clients read with fetch.
  - One shared file of example turns.
  - `Accept: */*` stays 415.
- **Errors (D-9t, D-9u, E2):**
  - Model failures are shown as EUR-CHAT-5041 (budget 4292); the EUR-LLM code goes only to the trace.
  - A refusal is a completed `refused` answer.
  - EUR-CHAT-5040 now also covers the turn's time limit.
- **Other:**
  - The `chat_turns` table without text, kept 90 days (D-9h, D-9v).
  - Freshness (`indexedAt`) recorded from day one (T1).
  - Resume from memory (D-9i), the limits (D-9m) and the detached turn (D-9b), as built in 0020.
  - Messaging keeps its tenant from the channel binding, the only exception to "tenant from the token" (E1).
  - The deadlines of D-9o.
  - `eurus.chat.turn.completed.v1` published with the trace update (D-9p).
- **Where the store changes land (D-9q, L14):** the writer token, the heartbeat outcomes, the text so far, read-time
  expiry and A1 to A3 go in one small control-plane pull request before piece 9.4.

## Additions after the independent review (2026-12-31)
Four fresh reviewers read the contract and the entry layer. These close what they found, within the decisions above:
- **Retry across servers:** the writer token is left out of `begin`'s request fingerprint, a replay never replaces the
  stored token hash, and `begin`'s reply says `writerMatches`. A writer whose token does not match never renews or
  finalizes: a live answer gets 409 EUR-CHAT-4091 with Retry-After, an ended one is replayed. The token is
  HMAC-SHA256 of the organization and the answer id with a per-process secret of at least 32 random bytes.
- **Nothing begun:** `persistence` gains `none` (the turn ended before `begin`, `begin` was refused, or the surface keeps
  no conversation). Messaging and evaluation turns appear in the event and the trace, with no conversation id.
- **Citations:** the store's citation gains `uri` and `sourceType`; the writer stores the streamed citation without its
  null fields. A test checks that every streamed answer in the example file is a valid finalize body.
- **Saving safely:** Stop is a flag checked between steps, never a cancel of a save already sent. The heartbeat is
  stopped before finalize. The lease is checked against `clock_timestamp()`, a heartbeat never shortens a lease, and an
  older one (`beat`) changes nothing. Finalize 404 is `conversation_deleted`; 401 is `unconfirmed`. After the fallback
  finalize the client gets `error` EUR-CHAT-5033 with `saved`.
- **The client contract:** `retryAfterSeconds` on `turn.completed` is present exactly when the save is unconfirmed, and
  is never short (the last renewal sent, plus 60 s, plus 5 s). `textLength` counts Unicode code points. A replayed
  stream's frames carry no `id`. `begin` runs before the response opens. Ids are derived from the organization, the
  person and the retry key.
- **Events:** `eurus.conversation.message.created.v1` also allows the finish reasons of A3.

## Consequences
- **Clients can tell what happened.** "Saved", "we gave up" and "someone else ended it" are distinct, and a client can
  check its streamed text against the saved one.
- **The user's token alone can no longer overwrite a live answer.** A second AI server cannot write over another's
  answer either.
- **More contract to keep.** The shared example file and the contract test keep both sides honest. The list of fields
  the entry layer does not send yet must shrink to nothing by piece 9.4.
- **Revisit with a second AI server:** strict expiry (L4), resume across servers (D-9i) and finalize through the outbox
  (D-9g).

## Alternatives considered
- **Structured output instead of the no-answer marker:** gives up token streaming.
- **A Redis turn state:** we have no Redis.
- **Search as a tool the model may call:** the model could skip it, and it costs an extra call.
- **Keep writing through a store outage:** unsafe while the sweeper can fail the row at any moment.
- **Rename `error` to avoid the EventSource clash:** EventSource cannot send our bearer token anyway, so clients use
  fetch.
