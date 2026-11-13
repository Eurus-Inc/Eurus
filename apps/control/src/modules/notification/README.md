# notification

Email, Teams, in-app and webhook notifications, templates, delivery log.

| | |
|---|---|
| MBD service | `eurus-notification-service` |
| Specification | MBD §6.8 |
| Spec slice | [`specs/notification.md`](../../../../../specs/notification.md) |
| Steps | 21 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/notifications`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
