# Spec slice: conversation
**App:** `apps/control` · **MBD service:** `eurus-conversation-service` · **Source:** MBD §6.5, §21.13, §17.4 · **First built:** W2

## API prefixes owned
- `/api/v1/conversations`, `/internal/v1/conversations`

## In scope (slice 1)
| Method | Path | Role | Result |
|---|---|---|---|
| POST | `/api/v1/conversations` | any tenant role | `{datasetIds: uuid[], title?}` → 201 `Conversation`. (MBD binds an assistant; assistants arrive in slice 2, so slice 1 binds datasets directly.) |
| GET | `/api/v1/conversations` | owner | cursor page of own conversations |
| GET | `/api/v1/conversations/{id}` | owner | `Conversation` |
| GET | `/api/v1/conversations/{id}/messages` | owner | cursor page of `Message`, oldest first |
| POST | `/internal/v1/conversations/{id}/messages` | caller's own token (tenant from token) | Appends one or two messages (user and assistant) from the orchestrator. Never routed by the edge. |

`Message`: `{messageId, conversationId, seq, role: user|assistant, content, citations: Citation[], answerMeta, createdAt}`.
`Citation`: `{index, documentId, datasetId, title, chunkId, snippet, pageFrom?, pageTo?}`.

Only the owner (`sub`) can read a conversation; anyone else gets 404.

## Data owned (schema `t_<orgKey>`)
`conversations(conversation_id uuid pk, owner_id text, title, dataset_ids uuid[], status, created_at, updated_at)`;
`messages(message_id uuid pk, conversation_id fk, seq int, role, content, citations jsonb, answer_meta jsonb, created_at, unique(conversation_id, seq))`.

## Out of scope (deferred)
Assistant binding, titles generation, pin/archive/delete, search, quick chat and temporary files, feedback, transcripts, variants (regenerate and edit), live-agent events.

## Acceptance checks
A conversation can be created, a turn stored through the internal endpoint appears in `messages` in order, and another user in the same tenant, or another tenant, gets 404.
