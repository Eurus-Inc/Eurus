# gateway

Model register, routing by model class, BYOK, budgets, failover, provider adapters, usage ledger.

| | |
|---|---|
| MBD service | `eurus-model-gateway` |
| Specification | MBD §6.15, §12 |
| Spec slice | [`specs/gateway.md`](../../../../../specs/gateway.md) |
| Steps | 6, 11 (see docs/BUILD-PLAN.md, section 5) |
| Status | Step 6 built: classes, call context, stream contract, time limits, cancellation, capability checks, vector spaces, usage records, the offline `local` provider ([decision 0016](../../../../../docs/decisions/0016-model-gateway.md)). Real providers at step 11 |

## API prefixes owned

- `/internal/v1/llm`
- `/api/v1/models`

## How to call it

```python
from eurus_ai.modules import gateway

req = gateway.ChatRequest(
    model_class=gateway.ModelClass.CHAT_STANDARD,
    context=gateway.CallContext(tenant=ctx, purpose="answer.generate", turn_id=turn_id),
    messages=(gateway.Message.user(gateway.source_block(1, chunk) + gateway.question_block(question)),),
)
async with gateway.stream(req) as events:  # closes the stream when the block ends, even after a break
    async for event in events:  # MessageStart, ContentDelta ..., then one MessageEnd or StreamError
        ...
```

Use `gateway.stream(...)` (or `contextlib.aclosing`) rather than a bare `async for ... break` over `chat_stream`:
Python does not close an async generator on `break`, so the provider connection and the usage record would wait for
the garbage collector.

## Files

| File | What |
|---|---|
| `types.py` | Classes, call context, requests, stream events, usage, capability profile |
| `gateway.py` | Resolve, the attempt runner (clocks, cancellation, events), embeddings |
| `register.py` | The step 6 register (local deployments and routes) |
| `capability.py`, `deadlines.py`, `estimate.py` | Capability checks and notes, time limits, token estimates |
| `metering.py` | Usage records and sinks |
| `adapters/base.py`, `adapters/local.py` | The adapter interface and the offline provider |
| `prompt_tags.py` | The source and question tags shared with the orchestrator |

## Rules

- Other modules import this module only through its public entry point (`index.ts` / `__init__.py`).
- This module is the only writer of the tables it owns.
- Callers ask for a class, never a model id. Only this module imports provider SDKs.
- Every stream ends with exactly one `MessageEnd` or `StreamError`; every attempt writes exactly one usage record.
