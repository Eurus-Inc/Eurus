# dataset

Datasets, sources, document metadata and status, members, versioned settings, uploads.

| | |
|---|---|
| MBD service | `eurus-dataset-service` |
| Specification | MBD §6.3 |
| Spec slice | [`specs/dataset.md`](../../../../../specs/dataset.md) |
| Steps | 3 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/datasets`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
