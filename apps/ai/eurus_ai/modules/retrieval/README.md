# retrieval

Hybrid retrieval, fusion, re-rank, access filtering.

| | |
|---|---|
| MBD service | `eurus-retrieval-service` |
| Specification | MBD §6.13, §10 |
| Spec slice | [`specs/retrieval.md`](../../../../../specs/retrieval.md) |
| Steps | 8 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/search`
- `/internal/v1/retrieve`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
