# governance

Audit log (sole writer), policies, approvals, usage-ledger views.

| | |
|---|---|
| MBD service | `eurus-governance-service` |
| Specification | MBD §6.9, §15 |
| Spec slice | [`specs/governance.md`](../../../../../specs/governance.md) |
| Steps | 20 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/governance`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
