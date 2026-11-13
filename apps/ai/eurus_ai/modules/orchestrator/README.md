# orchestrator

Conversational turn pipeline, SSE streaming, intent, clarification, answer generation.

| | |
|---|---|
| MBD service | `eurus-orchestrator-service` |
| Specification | MBD §6.14, §17.5 |
| Spec slice | [`specs/orchestrator.md`](../../../../../specs/orchestrator.md) |
| Steps | 9, 14 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/chat`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
