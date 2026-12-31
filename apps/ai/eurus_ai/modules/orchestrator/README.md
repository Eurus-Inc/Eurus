# orchestrator

Conversational turn pipeline, SSE streaming, intent, clarification, answer generation.

| | |
|---|---|
| MBD service | `eurus-orchestrator-service` |
| Specification | MBD §6.14, §17.5 |
| Spec slice | [`specs/orchestrator.md`](../../../../../specs/orchestrator.md) |
| Decision | [0020](../../../../../docs/decisions/0020-orchestrator-entry-points.md) |
| Steps | 9, 14 (see docs/BUILD-PLAN.md, section 5) |
| Status | Entry layer built; the answer pipeline is a placeholder (EUR-CHAT-5030) |

## How a question gets in

```mermaid
flowchart LR
    W["Web app / API<br/>POST .../turns"] --> FD
    M["Messaging channel<br/>ChannelHub.receive"] --> FD
    E["Evaluation, later workflows<br/>run_turn"] --> FD
    FD["Front door<br/>surface built? draining? question,<br/>idempotency, policy, limits, busy rule"] --> R["Runner<br/>(placeholder until step 9)"]
    R --> L[("Turn event log")]
    L --> S["SSE stream"]
    L --> D["Message delivery<br/>split, ledger, retries"]
    L --> X["Result (JSON / TurnResult)"]
```

Read in this order: `surfaces.py`, `policy.py`, `front_door.py`, `live.py`, `registry.py`, `api.py`, then
`channels/hub.py` and `channels/delivery.py`.

## API prefixes owned

- `/api/v1/chat`

## Tables owned

- `chat_deliveries` (the delivery ledger for messaging replies)

## Rules

- Other modules import this module only through its public entry point (`__init__.py`).
- This module is the only writer of the tables it owns.
- The surface and the policy are decided by code, never by a body, a message or the model.
