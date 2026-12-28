# Spec slice: ingestion

**App:** `apps/ai` · **MBD service:** `eurus-ingestion-service` · **Source:** MBD §6.11, §9 (§9.4 pipeline, §9.5 EDM and
parsers, §9.7 chunking, §9.9 embedding spaces, §9.10 processing log), §20.5.2 (tables) · **Steps:** 7 · **Decision:**
[0017](../docs/decisions/0017-ingestion.md) · **Design:** notes vault `steps/Step 7 Design.md` (and `Step 8 Design.md`
section 8.1 for what retrieval reads)

Turns uploaded documents into searchable chunks: text, Markdown and PDF (text layer only). Reads the file the control
plane stored, parses it in a killable child process, cuts it into chunks with a contextual heading, embeds them through
the gateway, stores them under a new index version, and answers `indexed` or `failed`. A deleted document is removed at
once and can never come back.

## API prefixes owned

- `/api/v1/ingestion` (read-only in step 7)

## In scope (step 7)

| Area | What |
|---|---|
| Events consumed | `eurus.dataset.document.uploaded.v1` on the outbox **lease** path (60 s lease, run limit 1,200 s, one slot per parse child); `eurus.dataset.document.deleted.v1` on the **short** path |
| Events published | `eurus.ingestion.document.indexed.v1` (`status` `indexed` or `partially_indexed`, `chunkCount`) and `.failed.v1` (`errorCode`, `step`), in the transaction that makes them true; subject `<orgKey>/document/<documentId>` |
| Visibility | Index versions with an active-version pointer: a run writes under a new version nobody reads; the switch checks every chunk and vector is there, moves the pointer and deletes every other version in one short transaction. During a re-index the previous version stays searchable |
| Fencing | `latest_attempt` and the `deleted` tombstone, checked under the state row's lock in every batch write, the switch and a failure. An older attempt never overwrites a newer one; a delete always wins |
| Fetch | Key must be `t-<orgKey>/<datasetId>/<documentId>` (`EUR-ING-1002`); size limit before reading; content re-check of the real bytes (archives, executables, scripts, type mismatch → `EUR-ING-1005`); a malware-scanner slot (no engine yet, so nothing is scanned; a scanner that reports an error refuses the file) |
| Parse child | `python -I -m eurus_ai.modules.ingestion.child` per document; JSON in and out (never pickle); environment without `EURUS_*`; wall clock 120 s + 30 s/MB (≤ 600 s); `RLIMIT_AS` 1,536 MiB (Linux) and `RLIMIT_CPU`; answer ≤ 64 MB; at most 2 at once per worker. Timeout or crash: transient the first time, permanent (`1008` / `1009`) the second time in the same attempt |
| Text | Strict UTF-8 after a BOM, paragraphs on blank lines, no heading guesses; `.csv` as text |
| Markdown | markdown-it-py (CommonMark + tables, front matter set aside); one block per top-level element from the source lines; heading stack for the section path; code and tables whole |
| PDF | pypdfium2: empty password first (`1010` if a password is needed, `1011` if damaged), page limit (`1013`), per-page triage (text ≥ 50 characters, blank, needs OCR); no text page → `1012`; pages > 30 % private-use / U+FFFD / `(cid:N)` dropped (`1015` if all); furniture (first/last two short lines repeated on ≥ half and ≥ 3 pages) removed; line-end hyphens joined only before a lower-case letter; outline → section paths; 1-based pages; any page needing OCR → `partially_indexed` |
| Cleaner | C0/C1 controls, U+FFFE/U+FFFF removed; `<|` `|>` rewritten; NFC; ligatures in PDF text; spaces collapsed |
| Chunker | MBD `structure` strategy: 512 tokens with the heading counted (heading ≤ 25 %), 64 tokens of whole-sentence overlap within a section, merge under 50, tables whole up to 1,024 else row groups with the header repeated and counted, code at line ends, a 4,000-character hard cap; chunks may span pages (page range and offsets); deterministic; `structure@1` |
| Tokens | The gateway's estimate `ceil(chars / 3.5)` behind one function (`tokens.count`) until step 11 |
| Keyword config | `english` when a stop-word test says the document is English, else `simple`, per document |
| Embedding | The dataset's locked space (`dataset_embedding_spaces`); 64 inputs per call, purpose `ingest.embed`; heading + content, never cut; 3 tries (2 s, 8 s, `Retry-After` ≤ 60 s) then the outbox retries; vectors reused by content hash within the space; every vector checked (size, finite, not zero) and L2-normalised |
| Space index | On a new space, ingestion builds its partial HNSW index (`halfvec_cosine_ops`, m 16, ef_construction 128) with `CREATE INDEX CONCURRENTLY`; the space becomes `ready` when the index is valid. Floors for step 8 stored on the space |
| Failures | Permanent → `failed` at once with a precise code. Transient → raise and let the outbox retry; the **fifth and last** delivery answers `failed` with the transient code (`1004`, `1017`, `1019`) instead of being parked |
| Delete | One transaction: tombstone (also when the delete comes first), all rows of the document removed, running job cancelled, a log line |
| Sweep | Hourly, one replica: leftover chunk versions older than an hour removed; spaces still `building` get their index built |
| Read API | Jobs, active chunks (keyset paging by `seq`), processing log; OrgAdmin, Admin, DatasetAdmin |
| Retrieval views | `v_retrieval_chunks_v1` (with `overlap_chars` from migration 2, step 8 N1), `v_retrieval_vectors_v1`, `v_retrieval_datasets_v1`: the only things retrieval reads |

## Out of scope (deferred)

| Item | Step |
|---|---|
| Real tokenizer, real embedding errors, the shrink ladder, 4 concurrent embedding calls, re-embed into a new space | 11 |
| Document summaries | 14 |
| PII tagging before embedding, injection screening of document text | 15 |
| Chunk-setting evaluation (overlap 0 vs 64, size, pySBD, heading inference for text) | 16 |
| Progress events, SSE, retry / cancel / reprocess API | 17 |
| CSV and XLSX as tables | 18 |
| `purged` events, deletion audit | 20 |
| S3 / MinIO object store adapter | 29 |
| OCR, Docling layout, DOCX/PPTX/HTML, page images, malware scanning engine, tenant fairness in the outbox claim | unscheduled |

## Endpoints

`contracts/openapi/ai.yaml`:

| Method and path | Action |
|---|---|
| `GET /api/v1/ingestion/jobs?documentId=` | `ingestion.jobs.read` |
| `GET /api/v1/ingestion/jobs/{jobId}` | `ingestion.jobs.read` |
| `GET /api/v1/ingestion/documents/{documentId}/chunks?after=&limit=` | `ingestion.chunks.read` |
| `GET /api/v1/ingestion/documents/{documentId}/logs?level=&limit=` | `ingestion.logs.read` |

Another tenant's document or job is `404 EUR-ING-1404`.

## Data owned (tenant schema, `migrations.py`)

`embedding_spaces`, `dataset_embedding_spaces`, `document_index_states`, `ingestion_jobs`, `document_processing_log`,
`chunks` (generated `tsv`: heading weight A, content weight B; GIN index), `chunk_embeddings` (`halfvec`, no fixed
size; one partial HNSW index per space, built at run time). Views for retrieval (step 8): `v_retrieval_chunks_v1`,
`v_retrieval_vectors_v1`, `v_retrieval_datasets_v1`. The migration creates the `vector` extension if it may, and
otherwise stops with a message naming the exact statement an administrator must run.

## Events published and consumed

Consumed: `eurus.dataset.document.uploaded.v1`, `eurus.dataset.document.deleted.v1`. Published:
`eurus.ingestion.document.indexed.v1`, `eurus.ingestion.document.failed.v1`. No schema changes.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `EURUS_PLATFORM_OBJECT_DIR` | `.data/objects` (dev only; required for the worker elsewhere) | The uploaded-file folder shared with the control plane (compose mounts one volume, read only here) |
| `EURUS_INGESTION_EMBED_BATCH_SIZE` | 64 | Inputs per gateway call |
| `EURUS_INGESTION_EMBED_RETRY_DELAYS_MS` | `2000,8000` | Waits between the 3 tries of a batch |
| `EURUS_INGESTION_MAX_FILE_BYTES` | 20 MB | Defence in depth |
| `EURUS_INGESTION_MAX_PAGES_PER_DOCUMENT` | 2000 | PDF page limit |
| `EURUS_INGESTION_MAX_TEXT_CHARS` | 8,000,000 | Extracted-text limit |
| `EURUS_INGESTION_MAX_CHUNKS_PER_DOCUMENT` | 5000 | Chunk limit |
| `EURUS_INGESTION_PARSE_CONCURRENCY_PER_POD` | 2 | Parse children at once (and consumer slots) |
| `EURUS_INGESTION_PARSE_TIMEOUT_S` | 120 | Base wall clock of a parse child (+ 30 s per MB, ≤ 600 s) |
| `EURUS_INGESTION_PARSE_MEMORY_MB` | 1536 | Address-space limit of a parse child (Linux) |
| `EURUS_INGESTION_RUN_LIMIT_S` | 1200 | Lease run limit; must be below `EURUS_CONTROL_INDEXING_TIMEOUT_MINUTES` × 60 (checked at start) |
| `EURUS_INGESTION_LEASE_S` | 60 | How long a claimed upload is hidden from other workers (MBD ADR-153) |
| `EURUS_INGESTION_EMBED_MAX_RETRY_AFTER_S` | 60 | Longest wait a provider's Retry-After may ask for |
| `EURUS_INGESTION_CHUNK_SIZE_TOKENS` / `_CHUNK_OVERLAP_TOKENS` / `_CHUNK_MIN_TOKENS` / `_TABLE_MAX_TOKENS` | 512 / 64 / 50 / 1024 | Chunking (MBD §9.7), platform-wide until dataset settings exist |
| `EURUS_INGESTION_HNSW_M` / `_HNSW_EF_CONSTRUCTION` | 16 / 128 | Vector index of a new embedding space (MBD §20.5.3) |
| `EURUS_INGESTION_MIN_SIMILARITY` / `_MIN_RELEVANCE` | 0.20 / 0.40 | Floors a new real-model space starts with (used by step 8) |
| `EURUS_INGESTION_LOCAL_MIN_SIMILARITY` / `_LOCAL_MIN_RELEVANCE` | 0.03 / 0.08 | The same for the offline `local` embedder |
| `EURUS_INGESTION_SWEEP_INTERVAL_S` / `_SWEEP_LEFTOVER_AGE_S` / `_SWEEP_BATCH` | 3600 / 3600 / 5000 | The leftover sweep |
| `EURUS_PLATFORM_OBJECT_READ_TIMEOUT_MS` | 30000 | One read from the uploaded-file folder |

## Acceptance checks

- AC-ING-02: a redelivered event changes nothing. AC-ING-04: during a re-index readers see only the old version, then
  only the new one. AC-ING-05: rate limits are retried with no duplicates. FR-ING-001 AC2: a second run of an attempt
  reuses the vectors and writes one set of chunks. FR-ING-003 AC1: a Markdown file with 5 sections gives ≥ 5 chunks
  with their heading trails.
- A deleted document is never visible again; an older attempt never overwrites a newer one.
- Every failure code the module can produce is registered; published events match their schemas.
- A 100-page text PDF is indexed in under 30 s with `local` (`tests/test_ingestion.py`).
