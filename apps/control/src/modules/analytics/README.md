# analytics

Facts from events, dashboards, exports.

| | |
|---|---|
| MBD service | `eurus-analytics-service` |
| Specification | MBD §6.7 |
| Spec slice | [`specs/analytics.md`](../../../../../specs/analytics.md) |
| Steps | 22 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/analytics`
- `/api/v1/reports`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
