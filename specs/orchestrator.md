# Spec slice: orchestrator
**App:** `apps/ai` · **MBD service:** `eurus-orchestrator-service` · **Source:** MBD §6.14, §17.5, §21.11 · **First built:** W2

## API prefixes owned
- `/api/v1/chat`

## In scope (slice 1)
`POST /api/v1/chat/conversations/{conversationId}/turns` with `{message}` → Server-Sent Events (MBD §21.11 conventions: `id: <streamId>:<seq>`, `event`, single-line JSON `data`, `retry: 3000` once, `: ping` heartbeats).

Event order: `turn.started {messageId}` → `status {stage: retrieving}` → `status {stage: generating}` → `delta {text}`… → `citation {index, documentId, datasetId, title, chunkId, snippet, pageFrom, pageTo}`… → `turn.completed {messageId, answerMeta}`. On failure after the stream has begun: `error {Problem}` as the last event. (MBD §17.5.7 names the token event `delta`; §6.14 agrees, §17.5.7 line 2159 says `token`. `delta` is used.)

Pipeline: load the conversation from the conversation module over its internal HTTP API, forwarding the caller's own bearer token → `retrieve` over the conversation's datasets → build a grounded prompt (numbered sources, "answer only from the sources, cite with [n]", answer-or-say-you-cannot) → `chat_stream` (`chat.standard`) → keep only citations whose `[n]` appear in the answer → store the user and assistant messages through `POST /internal/v1/conversations/{id}/messages`.

**No-answer rule:** when retrieval returns nothing, the pipeline does not call the model; it streams a fixed "I could not find this in the available sources" text with no citations (MBD §11.2).

`answerMeta`: `{model, timings{retrieveMs, firstTokenMs, totalMs}, chunkIds, groundedness: null}`. Per-stage timings are recorded from day one (latency practice, `docs/ARCHITECTURE.md`).

## Out of scope (deferred)
Guard checkpoints, query rewrite, intent and clarification, groundedness check, regenerate/edit, resumable streams (`Last-Event-ID`), assistants and personas, history in the prompt (single-turn only in slice 1), images and visual answers.

## Acceptance checks
After a document is indexed, a question about it streams a cited answer and the turn is stored; a question the sources cannot answer returns the no-answer text without calling the model; another user's conversation id returns 404; the first `delta` arrives before the model has finished.
