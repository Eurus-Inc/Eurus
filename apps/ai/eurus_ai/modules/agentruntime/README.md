# agentruntime

EWF to LangGraph execution, runs, checkpoints, human approvals, classification runtime.

| | |
|---|---|
| MBD service | `eurus-agent-runtime` |
| Specification | MBD §6.17, §18.5 |
| Spec slice | [`specs/agentruntime.md`](../../../../../specs/agentruntime.md) |
| Steps | 27 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/runs`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
