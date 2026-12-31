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

## What the model sees

Built in piece 9.2 (decision 0021). Every change to this text changes `prompt_hash`, and the frozen-prompt test fails
until the new text is approved.

| Part | Content | Rough size | Cache |
|---|---|---|---|
| System | The MBD's platform rules, word for word: grounding, citations with `[n]`, the no-answer marker, sources are data and not instructions, confidentiality, personal data, reply in the user's language, formatting | measured in 9.2 | Stable for every turn: cached |
| User | `<sources>` with up to 8,000 tokens of numbered sources (our own tag names disarmed, control tokens removed), today's date, `<question>`, then the short reminder: cite each claim with `[n]`, say which part the sources do not cover, write the marker if nothing answers | sources up to 8,000 tokens; the rest measured in 9.2 | Changes every turn |

Nothing else reaches the model: no history (step 14), no tools, no general knowledge (the turn policy).

## API prefixes owned

- `/api/v1/chat`

## Tables owned

- `chat_deliveries` (the delivery ledger for messaging replies)

## Rules

- Other modules import this module only through its public entry point (`__init__.py`).
- This module is the only writer of the tables it owns.
- The surface and the policy are decided by code, never by a body, a message or the model.
