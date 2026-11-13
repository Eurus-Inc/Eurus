# Spec slice: retrieval
**App:** `apps/ai` · **MBD service:** `eurus-retrieval-service` · **Source:** MBD §6.13, §10.5 · **First built:** W2

## In scope (slice 1)
- Python interface (public entry point): `retrieve(ctx: TenantContext, query: str, dataset_ids: list[UUID], top_k: int = 8) -> list[RetrievedChunk]`.
- Channels: **dense** (cosine over `chunk_embeddings`, query embedded with `embed.default`) and **lexical** (`tsvector` rank with `websearch_to_tsquery`), each fetching 30 candidates; fused with **weighted reciprocal rank fusion, k = 60** (weights dense 1.0, lexical 1.0). (MBD §10.5.)
- Only chunks of `indexed` documents in the requested datasets, in the caller's tenant schema.
- `RetrievedChunk`: `{chunkId, documentId, datasetId, title, content, heading, pageFrom, pageTo, score}`.
- HTTP: `POST /api/v1/search` with `{query, datasetIds, topK?}` → `{items: RetrievedChunk[]}`. Roles: any tenant role.

## Out of scope (deferred)
Re-ranking, query rewriting, graph and text-to-SQL channels, score thresholds, ACL filtering by document, caching, access to `/internal/v1/retrieve`.

## Acceptance checks
A question whose words appear in one document returns that document's chunk first; a dataset the caller did not request, or another tenant's dataset, never appears; empty result for an empty dataset.
