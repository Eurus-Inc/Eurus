# connectorhub

Connector instances, credential references, sync cursors, MCP tool servers.

| | |
|---|---|
| MBD service | `eurus-connector-hub` |
| Specification | MBD §6.18, §19 |
| Spec slice | [`specs/connectorhub.md`](../../../../../specs/connectorhub.md) |
| First built | W9, W11 |
| Status | Skeleton only: no endpoints or tables yet |

## API prefixes owned

- `/api/v1/connectors`

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
