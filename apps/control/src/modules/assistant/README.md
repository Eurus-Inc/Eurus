# assistant

Assistants (personas), prompt registry, channel bindings, persona library, runtime profile.

| | |
|---|---|
| MBD service | `eurus-assistant-service` |
| Specification | MBD §6.4, §13, §17.2 |
| Spec slice | [`specs/assistant.md`](../../../../../specs/assistant.md) |
| Steps | 13 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/assistants`
- `/api/v1/prompts`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
