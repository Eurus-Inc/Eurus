# conversation

The chat-history store: conversations, turns (one question and its answers), messages, thumbs feedback, and the
per-tenant conversation settings. It also owns the turn lock and the retry records (decision 0014).

| | |
|---|---|
| MBD service | `eurus-conversation-service` |
| Specification | MBD §6.5, §17.4–§17.7 |
| Spec slice | [`specs/conversation.md`](../../../../../specs/conversation.md) |
| Steps | 4 (see docs/BUILD-PLAN.md, section 5) |
| Status | Step 4 built: store, turn engine for the orchestrator, sweeper. No streaming (step 9). |

## Files, in reading order

1. `conversation.limits.ts`: every fixed number (3 variants, 500 turns, 60 s lease...).
2. `migrations.ts`: the six tables and the database rules that enforce the hard rules.
3. `turn.service.ts`: begin, heartbeat, cancel, finalize: what the orchestrator calls.
4. `conversation.service.ts`: what the user calls: conversations, history, variants, edit versions, feedback, settings.
5. `conversation.repository.ts`: all SQL. `conversation.sweeper.ts`: abandoned answers, purge, retention.
6. `conversation.validate.ts`, `conversation.views.ts`, `conversation.events.ts`, the two controllers.

## API prefixes owned

- `/api/v1/conversations`, `/api/v1/feedback`, `/api/v1/conversation-settings`
- `/internal/v1` (orchestrator-facing; must be blocked at the edge in the pilot)

## Rules

- Other modules import this module only through its public entry point (`index.ts`).
- This module is the only writer of the tables it owns.
- Every query names the owner; another user's conversation is 404, never 403.
- Events carry ids and numbers only, never text.
