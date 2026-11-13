# guardrails

Personal-data redaction, injection defence, moderation, topic policies, groundedness.

| | |
|---|---|
| MBD service | `eurus-guardrails-service` |
| Specification | MBD §6.16, §15.2 |
| Spec slice | [`specs/guardrails.md`](../../../../../specs/guardrails.md) |
| Steps | 15 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/internal/v1/guard`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
