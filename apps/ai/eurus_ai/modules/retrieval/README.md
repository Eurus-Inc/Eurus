# retrieval

Hybrid search over the chunks ingestion publishes, with a score from 0 to 1 and a reason when nothing fits.

| | |
|---|---|
| MBD service | `eurus-retrieval-service` |
| Specification | MBD §6.13, §10 |
| Spec slice | [`specs/retrieval.md`](../../../../../specs/retrieval.md) |
| Decision | [0018](../../../../../docs/decisions/0018-retrieval.md) |
| Steps | 8 (see docs/BUILD-PLAN.md, section 5) |
| Status | Built in step 8: `retrieve()`, `neighbours()`, `POST /api/v1/search`, query log |

## How one search travels

1. `service.retrieve` checks every limit, then `scope.resolve` reads ingestion's dataset view once: which requested
   datasets have visible documents, and in which embedding space.
2. `query_embed.embed_question` embeds the question once per space through the gateway, in the space's own model.
3. `statement.build` writes ONE statement per space: dense (exact, or the space's HNSW index above 20,000 chunks),
   lexical (strict, then relaxed below 10 hits), the pool, and the cosine of every candidate.
4. `fuse.rrf` merges the two channels by rank; `score.choose` keeps a pool of topK × 2, scores by cosine, cuts at the
   floor, caps 4 chunks per document and orders by score.
5. Every row is checked against the scope again, and `querylog.write` records the search (never failing it).

Read first: `service.py` (the order and the failure rules), then `statement.py` (all the SQL), then `score.py` (the
rules that decide the list).

## API prefixes owned

- `/api/v1/search` (OrgAdmin, Admin, DatasetAdmin, Builder)
- `/internal/v1/retrieve` (declared; the orchestrator calls `retrieve()` in the same process)

## Rules

- Other modules import this module only through its public entry point (`__init__.py`).
- Reads only ingestion's views `v_retrieval_chunks_v1`, `v_retrieval_vectors_v1`, `v_retrieval_datasets_v1`; writes
  only its own `retrieval_query_logs`.
- The question, the vector and every id are SQL parameters. Only the HNSW form writes the space id and the vector size
  into the SQL text, from ingestion's own table, checked first.
- `score` is the only relevance. Raw channel numbers are diagnostics.
- An empty answer always has a `noContextReason`; a failure is always an error code.
- Never log the question: it goes only into the query log (Restricted, 30 days).
