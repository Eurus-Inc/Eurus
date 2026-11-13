# ingestion

Fetch, parse, OCR, chunk, embed, summarise; owns the chunk index.

| | |
|---|---|
| MBD service | `eurus-ingestion-service` |
| Specification | MBD §6.11, §9 |
| Spec slice | [`specs/ingestion.md`](../../../../../specs/ingestion.md) |
| Steps | 7 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/ingestion`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
