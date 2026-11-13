# conversation

Conversations, messages, citations, feedback, quick chat.

| | |
|---|---|
| MBD service | `eurus-conversation-service` |
| Specification | MBD §6.5, §17.4 |
| Spec slice | [`specs/conversation.md`](../../../../../specs/conversation.md) |
| Steps | 4 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/conversations`
- `/api/v1/feedback`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
