# evaluation

Evaluation sets and runs, LLM-as-judge, publish gates.

| | |
|---|---|
| MBD service | `eurus-evaluation-service` |
| Specification | MBD §6.19, §14 |
| Spec slice | [`specs/evaluation.md`](../../../../../specs/evaluation.md) |
| Steps | 16 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/evaluations`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
