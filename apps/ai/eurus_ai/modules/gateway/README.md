# gateway

Model register, routing by model class, BYOK, budgets, failover, provider adapters, usage ledger.

| | |
|---|---|
| MBD service | `eurus-model-gateway` |
| Specification | MBD §6.15, §12 |
| Spec slice | [`specs/gateway.md`](../../../../../specs/gateway.md) |
| Steps | 6, 11 (see docs/BUILD-PLAN.md, section 5) |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/internal/v1/llm`
- `/api/v1/models`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
