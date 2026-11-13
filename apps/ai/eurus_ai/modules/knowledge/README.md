# knowledge

DDE Domain Packs, ontologies, data contracts, structured tables, graph extraction and retrieval.

| | |
|---|---|
| MBD service | `eurus-knowledge-service` |
| Specification | MBD §6.12, §7, §8 |
| Spec slice | [`specs/knowledge.md`](../../../../../specs/knowledge.md) |
| Steps | 18, 19 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/domains`
- `/api/v1/graph`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
