# Spec slice: ingestion
**App:** `apps/ai` (worker role) · **MBD service:** `eurus-ingestion-service` · **Source:** MBD §6.11, §9, §20.5 · **First built:** W2

## In scope (slice 1)
- A worker consumes `eurus.dataset.document.uploaded.v1` from the outbox (see chassis: outbox/inbox).
- Steps: fetch the file from the object store, parse, chunk, embed through the gateway (`embed.default`), write chunks and embeddings, publish `eurus.ingestion.document.indexed.v1` (or `.failed.v1` with `errorCode` and `step`).
- **Parsing:** `text/plain` and `text/markdown` as UTF-8; `application/pdf` text layer via `pypdf` (page numbers kept). No OCR yet.
- **Chunking (MBD §9.7, simplified):** structure-aware for Markdown headings (section path kept, `heading` recorded); fixed windows otherwise. Size 512 tokens, overlap 64, minimum 50. Slice 1 counts a token as one whitespace-separated word times 1.3 (the MBD's `o200k_base` tokenizer is added with real providers). Contextual header `"<title> > <section path>"` is prepended to the indexed text. Chunks never cross a page break for PDFs in slice 1.
- Idempotent: re-processing the same document and content version replaces its chunks (deterministic chunk ids: UUIDv5 over `documentId:contentVersion:seq`).

## Data owned (schema `t_<orgKey>`, created lazily by this module's migrations)
`chunks(chunk_id uuid pk, dataset_id, document_id, content_version, seq, content, content_tokens, heading, section_path text[], page_from, page_to, tsv generated, content_hash, created_at, unique(document_id, content_version, seq))`;
`chunk_embeddings(chunk_id fk, embedding_model text, embedding vector, primary key(chunk_id))`.
Slice-1 simplification: untyped `vector` column and exact (non-indexed) cosine search; an HNSW index per embedding space is added when real providers fix the dimensions.

## Limits and failure handling
- At most 2,000 chunks per document (`EUR-ING-1006`, step `chunk`); chunks are capped at 4,000 characters, so text without spaces is still split.
- The object key must belong to the event's own tenant (`t-<orgKey>/...`).
- A malformed event, or one whose processing keeps raising, is retried up to 5 times and then marked dead for the consumer (`platform.outbox_failures` keeps the last error); the document is then marked failed (`EUR-ING-1005`, step `write`). Parse, embed and fetch failures are a normal `failed` outcome and are not retried.

## Out of scope (deferred)
DOCX/PPTX/XLSX/HTML, OCR and images, tables, web crawl, connectors, per-dataset ingestion settings, summaries, reprocess/delete API, retries with a dead-letter queue (a failed event is recorded as failed, no retry), job table and processing log.

## Acceptance checks
Uploading a text file produces chunks with embeddings and an `indexed` event; a corrupt PDF produces a `failed` event with an error code; re-running the same event leaves the chunk count unchanged.
