# Spec slice: gateway
**App:** `apps/ai` · **MBD service:** `eurus-model-gateway` · **Source:** MBD §6.15, §12 · **First built:** W2 (local provider), W3 (real providers)

The only module that talks to a model. Callers ask for a **model class**, never a model ID.

## In scope (slice 1)
- Model classes: `chat.standard`, `chat.fast`, `embed.default` (others are defined but unmapped).
- Python interface used by other modules (the module's public entry point):
  - `embed(model_class, texts) -> EmbedResult{vectors, model, dimensions, usage}`
  - `chat_stream(model_class, messages, *, max_tokens) -> AsyncIterator[ChatDelta]`
- Route table (settings): model class → provider and model. Default for local development: provider `local`.
- **`local` provider (no keys, no network, deterministic):** `embed` returns 256-dimensional hashed bag-of-words vectors, L2-normalised, so related texts have higher cosine similarity. `chat_stream` answers extractively: it reads the numbered sources in the prompt and streams the most relevant sentences with their `[n]` markers, or says it cannot answer when there are no sources. It exists so the whole pipeline is testable without provider keys, and for evaluation baselines.
- Usage records (tokens in/out, model, class, latency) are written to the log; the usage ledger table arrives with budgets.

## Out of scope (deferred)
Anthropic, OpenAI, Gemini and OpenAI-compatible adapters (next slice), BYOK, budgets, failover chains, parameter translation, caching, the internal HTTP API (`/internal/v1/llm`). Other modules call the Python interface in-process for now.

## Acceptance checks
Same text embeds to the same vector; similar texts score higher than unrelated ones; `chat_stream` yields incremental deltas and ends with a final usage record; an unmapped model class raises `EUR-LLM-1001`.
