# tenant

Organizations, plans and quotas, tenant settings, provisioning, BYOK credential references.

| | |
|---|---|
| MBD service | `eurus-tenant-service` |
| Specification | MBD §6.1 |
| Spec slice | [`specs/tenant.md`](../../../../../specs/tenant.md) |
| Steps | 1, 2 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/orgs`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
