# workflow

EWF workflows, tool registry, triggers, taxonomies, routing tables, AI-assisted design.

| | |
|---|---|
| MBD service | `eurus-workflow-service` |
| Specification | MBD §6.10, §18.4 |
| Spec slice | [`specs/workflow.md`](../../../../../specs/workflow.md) |
| Steps | 26 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/workflows`
- `/api/v1/tools`
- `/api/v1/taxonomies`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
