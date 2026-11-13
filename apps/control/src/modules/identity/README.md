# identity

Users, groups, roles, invitations, service accounts, API keys; hosts the Eurus STS.

| | |
|---|---|
| MBD service | `eurus-identity-service` |
| Specification | MBD §6.2, §16 |
| Spec slice | [`specs/identity.md`](../../../../../specs/identity.md) |
| Steps | 2, 12 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/users`
- `/api/v1/groups`
- `/api/v1/auth`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
