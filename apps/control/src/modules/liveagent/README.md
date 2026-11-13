# liveagent

Hand-off requests, queues, assignments, WebSocket live sessions.

| | |
|---|---|
| MBD service | `eurus-liveagent-service` |
| Specification | MBD §6.6, §17.11 |
| Spec slice | [`specs/liveagent.md`](../../../../../specs/liveagent.md) |
| Steps | 23 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/handoffs`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
