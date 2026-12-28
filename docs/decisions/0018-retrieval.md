# 0018. Retrieval: one statement per embedding space, cosine as the one score, floors per space, no reranker yet
Status: accepted · Date: 2026-12-28 · Departs from MBD §6.13 (lexical-only fallback when embedding fails), §10.4
(per-tenant reader roles and RLS), §10.10 ADR-242 (Redis caches), §10.14 (per-channel degradation), ADR-236 (rerank on
by default in P1) and §21.13.9 (every User may call search)

## Context
Step 8 builds retrieval: hybrid search over the chunks ingestion publishes, with a score people can trust and a reason
when nothing fits. The design note (`steps/Step 8 Design.md`) asked decisions D-8a to D-8w, and three more came up
afterwards (N1 to N3, `steps/Step 8 Decisions to Answer.md`). D-8b (seven additions to step 7) was already built into
ingestion. On 2026-12-28 the owner accepted every lean.

## Decision
- **D-8a:** in: dense and lexical channels, RRF, a [0, 1] score, floors, `noContextReason`, dataset availability and
  scope, exact and HNSW forms, one deadline, diagnostics, a query log, `POST /api/v1/search` and the in-process
  `retrieve()`. Out: reranker, rewrite, multi-query, graph, structured, caches, context assembly, highlights, paging,
  `/internal/v1/retrieve` over HTTP.
- **D-8c:** `POST /api/v1/search` is for OrgAdmin, Admin, DatasetAdmin and Builder (`search.query`); end users search
  through assistants from step 13 (MBD ADR-105; departs from §21.13.9 for now).
- **D-8d:** the orchestrator calls `retrieve()` in the same process.
- **D-8e, D-8f:** score = cosine similarity clamped to [0, 1]; a recall floor and a default precision floor stored per
  embedding space; `minRelevance` from the request, else the space, else the platform (0.4). RRF picks a pool of
  `topK × 2`; the final order is the score.
- **D-8g, D-8h, D-8i:** `websearch_to_tsquery` in both keyword configurations, a relaxed pass below 10 strict hits;
  exact search up to 20,000 visible chunks, the space's partial HNSW index above (iterative scan); both channels in ONE
  statement per space (one snapshot; departs from §10.14's per-channel degradation).
- **D-8j:** a space that cannot be embedded is skipped and reported; all failing is `503 EUR-RET-0503`; no lexical-only
  fallback (departs from §6.13: unscored results would break the floor).
- **D-8k, D-8w:** at most 4 chunks per document while filling `topK` (the owner raised the lean's 3 to 4 on
  2026-12-28); the cap and the pool factor are settings.
- **D-8l, D-8m:** a query log with the question (Restricted, 30 days), also for failed searches, written in the
  background after the answer so it never delays it (a row being written when the process stops is lost);
  diagnostics always in `retrieve()`.
- **D-8n:** the MBD's codes `EUR-RET-4221`, `4222`, `4223`, `5041` and `0503`; `4031` in step 13.
- **D-8o, D-8p, D-8q, D-8r:** one query text; no caches (departs from ADR-242; revisited in step 11); no reranker,
  `reranked: false` (departs from ADR-236 for now); only `documentIds` as a filter.
- **D-8s, D-8t, D-8u, D-8v:** 300-character snippets; the §21.14.7 response plus our fields; the request limits;
  4,000 ms by default with 1,500 ms for the embedding and 2,000 ms for the statement, and the chassis `tenant_tx` gains
  an optional pool-wait timeout.
- From the independent review: an empty `documentIds` list is refused rather than meaning "all"; an index search that
  finds too few chunks (it stopped early on a small part of a big space) runs again exactly; a question of only
  excluded words (`-leave`) skips the strict keyword pass.
- **N1:** results carry `seq`, `section_id`, `page_offsets` and `overlap_chars`, and `neighbours()` returns adjacent
  chunks for step 9; ingestion's migration 2 adds `overlap_chars` to `v_retrieval_chunks_v1`.
- **N2:** a small evaluation set (about 30 questions on a fixed corpus) prints recall at 8 and fails below a low bar.
- **N3:** a failed re-index should keep the old searchable version; fixed separately in ingestion, not in this step.
- The scope is enforced by the schema pin plus SQL filters and a second-defence check on every row (departs from
  §10.4's reader roles and RLS, which stay a platform-wide decision).

## Consequences
- The score means the same thing everywhere and the floor can be tuned per model; a reranker later must return a
  calibrated [0, 1] relevance and fail open to the cosine.
- One statement cannot abandon one slow channel on its own; the whole statement has the deadline.
- The `local` floors are calibrated by a test, not copied from real models; step 11 must measure the real model's.
- Revisit the single statement if one channel becomes slow at scale, and the cache when a real model makes the
  embedding call costly.

## Alternatives considered
- Two statements in parallel: two connections and two snapshots, so a delete could show in one channel only.
- RRF as the shown score: not a relevance, cannot be compared with a floor, and goes up and down down the list.
- Lexical-only results when embedding fails: no [0, 1] score, so the no-answer rule could not judge them.
- One fixed 0.4 floor for every model: cosine ranges differ by model (the MBD's own example: 0.20 versus 0.70).
