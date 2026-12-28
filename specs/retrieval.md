# Spec slice: retrieval

**App:** `apps/ai` · **MBD service:** `eurus-retrieval-service` · **Source:** MBD §6.13, §10 (§10.4 scope, §10.5 channels,
fusion and score, §10.13 retrieve contract, §10.14 budgets), §21.14.7 (search API), §20.5.3 (vector index) · **Steps:** 8 ·
**Decision:** [0018](../docs/decisions/0018-retrieval.md) · **Design:** notes vault `steps/Step 8 Design.md`

Finds the chunks of the requested datasets that best answer one question, each with a score from 0 to 1, and says why
when nothing is good enough. Reads only what ingestion publishes (its three `v_retrieval_*_v1` views); writes only its
own query log.

## API prefixes owned

- `/api/v1/search` (built in step 8)
- `/internal/v1/retrieve` (declared; the HTTP route waits for a caller in another process, D-8d)

## In scope (step 8)

| Area | What |
|---|---|
| Doors | `POST /api/v1/search` for OrgAdmin, Admin, DatasetAdmin, Builder (action `search.query`, D-8c); the in-process `retrieve(ctx, RetrieveRequest)` for the orchestrator (D-8d); `neighbours(ctx, refs, dataset_ids=...)` for step 9's context assembly (N1) |
| Request limits | Query 1-4,000 characters after NFC and whitespace collapse (`EUR-RET-4221`); 1-20 dataset ids, duplicates removed; `topK` 1-32 (default 8); `minRelevance` 0-1; strategy `hybrid` (default) or `semantic`, anything else or `rerank: true` is `EUR-RET-4222`; filters only `documentIds` (1-100; an empty list is refused, never "all"), anything else `EUR-RET-4223`; unknown fields `EUR-API-0400`. Checked before any work |
| Scope | Requested ∩ allowed (a `ScopePolicy`; step 8 returns the request unchanged, the route being open only to dataset managers and builders). An empty list is an error, never "all". `documentIds` can only narrow. Fails closed |
| Availability | Per dataset from `v_retrieval_datasets_v1`: `ready`, `partially_ready`, `indexing`, `empty` (also an unknown id), `embedding_unavailable`. Nothing searchable → empty answer `no_ready_documents`, no model call |
| Embedding | One `gateway.embed` per embedding space of the searched datasets, purpose `retrieve.embed_query`, `input_type="query"`, the space's own `vector_space_id`. Vector checked (space, size, finite, not zero) and L2-normalised. A space that cannot be embedded: its datasets `embedding_unavailable`, `degraded` names it, the others are searched; all spaces failed → `503 EUR-RET-0503` (with `Retry-After` when retryable). No lexical-only fallback (D-8j) |
| One statement per space | Dense, lexical, the pool and the cosine of every candidate in one SQL statement: one round trip, one snapshot (D-8i). `SET LOCAL statement_timeout`, `hnsw.ef_search` 100, `hnsw.iterative_scan` `relaxed_order`, `hnsw.max_scan_tuples` 20,000 |
| Dense | Exact scan up to 20,000 visible chunks, when the space's HNSW index is not ready, or when `documentIds` are given; otherwise the partial HNSW index (the space id and size written into the SQL from our own table). 100 raw nearest rows, then visibility, then the space's recall floor `min_similarity`, then the best 50 (D-8h). An index search that finds fewer chunks than the datasets hold (it stopped early) runs again in the exact form |
| Lexical | `websearch_to_tsquery` in both `english` and `simple`, each chunk matched with its own configuration; `ts_rank_cd(…, 32)` orders the list only. A relaxed "any word" pass (word characters only, English stop words and `-excluded` words removed, ≤ 32 words) runs only when the strict pass finds fewer than 10. A question of only excluded words has no strict pass. Strict hits rank above relaxed ones. Best 50 (D-8g) |
| Fusion | Weighted RRF over a list of channels, k = 60, weights 1.0 / 1.0, tie-break by chunk id; keeps `topK × 2` candidates (the pool factor, a setting) |
| Score | `score` = the cosine similarity, clamped to [0, 1], for every candidate (also word-only ones). Floor `minRelevance`: the request, else the space's `min_relevance`, else `EURUS_RETRIEVAL_MIN_RELEVANCE` (0.4). All below → `below_threshold`; nothing found → `no_candidates` (D-8e) |
| Diversity and order | Soft cap of 4 chunks per document while filling `topK`, refilled from the held-back ones; final order score, then RRF, then chunk id; ranks 1…n (D-8f, D-8k) |
| Second defence | Every returned row is checked to be in a searched dataset (and in `documentIds` when given); a row that is not fails the search with `EUR-API-0500` |
| Result | §10.13 fields: ids, versions, title, heading, section path and id, seq, pages and page offsets, kind, text without the heading, overlap characters, score, per-channel scores, channels; `queryId`, `noContextReason`, `datasetAvailability`, `degraded`, `reranked: false`, `diagnostics` (always in `retrieve()`, on request in the route). The route adds a 300-character plain-text snippet (D-8s) |
| Deadline | 4,000 ms, or the caller's if shorter (step 9 passes 1,200 ms). The embedding gets at most 1,500 ms of it, the statement at most 2,000 ms; the pool wait is bounded by the time left. Out of time → `504 EUR-RET-5041` (D-8v) |
| Query log | One `retrieval_query_logs` row per search, also for failed ones, written in the background after the answer (it never delays it) with a 200 ms limit; a failure only logs. The question text is Restricted data, kept 30 days (a daily sweep in the worker) (D-8l) |
| Neighbours | `neighbours()` returns the previous and next visible chunk of the same document version and section for given chunks, inside the given datasets (step 9 merges and expands with it; N1) |

## Out of scope (deferred)

| Item | Step |
|---|---|
| Real embedding model, measured floors, query-embedding cache (D-8p, D-11n), reranker decision (D-8q) | 11 |
| Assistant scope and settings, `EUR-RET-4031`, user-facing search through assistants | 13 |
| Query rewrite and up to 3 search queries (D-8o) | 14 |
| Screening retrieved chunks | 15 |
| Golden set, `custom` mode, tuning, query-log reading API, code lookup in titles, BM25 | 16 |
| Highlights, paging, `GET /api/v1/search?q=`, `openUrl` | 17 |
| Structured (text-to-SQL) and graph channels | 18, 19 |
| Dataset grants, document ACL trimming | 20 |
| `POST /internal/v1/retrieve` over HTTP | when a caller in another process exists |

## Endpoints

- `POST /api/v1/search` (MBD §21.14.7 shape plus `noContextReason`, `datasetAvailability`, `degraded`, `diagnostics`;
  `page.nextCursor` always `null`). Contract: `contracts/openapi/ai.yaml`.

## Data owned

- `retrieval_query_logs` (tenant schema): `query_id`, `ts`, `origin`, `actor_sub`, `turn_id`, `query_text`,
  `dataset_ids`, `mode`, `top_k`, `min_relevance`, `result_count`, `no_context_reason`, `error_code`, `result_chunk_ids`,
  `result_scores`, `degraded`, `diagnostics`, `total_ms`.
- Reads (never writes) ingestion's `v_retrieval_chunks_v1` (with `overlap_chars` since ingestion's migration 2),
  `v_retrieval_vectors_v1`, `v_retrieval_datasets_v1`.

## Events published and consumed

None in step 8.

## Settings

| Setting | Default | Range |
|---|---|---|
| `EURUS_RETRIEVAL_TIMEOUT_MS` | 4,000 | 200-30,000 |
| `EURUS_RETRIEVAL_EMBED_TIMEOUT_MS` | 1,500 | 100-10,000 |
| `EURUS_RETRIEVAL_STATEMENT_TIMEOUT_MS` | 2,000 | 100-30,000 |
| `EURUS_RETRIEVAL_SCOPE_TIMEOUT_MS` | 500 | 50-10,000 |
| `EURUS_RETRIEVAL_CANDIDATES_PER_CHANNEL` | 50 | 10-200 |
| `EURUS_RETRIEVAL_RRF_K` | 60 | 1-200 |
| `EURUS_RETRIEVAL_TOP_K` | 8 | 1-32 |
| `EURUS_RETRIEVAL_POOL_FACTOR` | 2 | 1-8 |
| `EURUS_RETRIEVAL_MIN_RELEVANCE` | 0.4 | 0-1 |
| `EURUS_RETRIEVAL_MAX_PER_DOCUMENT` | 4 | 1-32 |
| `EURUS_RETRIEVAL_LEXICAL_RELAX_BELOW` | 10 | 0-50 |
| `EURUS_RETRIEVAL_EXACT_MAX_CHUNKS` | 20,000 | 0-200,000 |
| `EURUS_RETRIEVAL_HNSW_EF_SEARCH` | 100 | 40-400 |
| `EURUS_RETRIEVAL_HNSW_ITERATIVE_SCAN` | `relaxed_order` | `off`, `strict_order`, `relaxed_order` |
| `EURUS_RETRIEVAL_HNSW_MAX_SCAN_TUPLES` | 20,000 | 1,000-1,000,000 |
| `EURUS_RETRIEVAL_QUERY_LOG_RETENTION_DAYS` | 30 | 1-365 |
| `EURUS_RETRIEVAL_QUERY_LOG_WRITE_TIMEOUT_MS` | 200 | 20-5,000 |
| `EURUS_RETRIEVAL_QUERY_LOG_SWEEP_INTERVAL_S` | 86,400 | 60-604,800 |

## Acceptance checks

- A chunk of a dataset not named, of another tenant, of a deleted or failed document, or of a version not active is
  never returned (randomised scope test; versions during a re-index).
- Every score is in [0, 1] and the list is in falling score order; the same request twice gives the same list.
- `minRelevance = 1.0` gives `below_threshold` (AC-RET-02); empty, indexing-only and unknown datasets give
  `no_ready_documents` with no embedding call.
- A space with no gateway route is skipped and reported; all spaces failing is `503 EUR-RET-0503`; a slow embedding or
  statement ends in `504 EUR-RET-5041` before the deadline.
- The HNSW form uses the space's index (`EXPLAIN`); the exact form does not; HNSW top 50 overlaps exact top 50 by ≥ 90 %.
- The `local` floors separate related from unrelated pairs on a fixed corpus; a small evaluation set prints recall at 8.
- 20,000 chunks: p95 of the exact path under 300 ms.
