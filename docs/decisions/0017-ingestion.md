# 0017. Ingestion: one lease consumer, index versions behind a pointer, a killable parse child, codes from 1001
Status: accepted · Date: 2026-12-27 · Departs from MBD §9.4 (staged queues, `is_active` per chunk), §9.9 (dataset lock on
dataset-service), §9.16 (code range 0001-0999) and §9.7 (`o200k_base` token counts, for now)

## Context
Step 7 builds ingestion: text, Markdown and PDF into searchable chunks. The happy path is small; what makes it
trustworthy is everything around it: a deleted document must disappear at once, a hostile PDF must not hang the worker,
a provider hiccup must not fail a document for good, a retry must never duplicate chunks, and an older attempt must
never overwrite a newer one. The design note (`steps/Step 7 Design.md`) asked decisions D-7a to D-7w; the step 8 design
asked D-8b (seven additions to step 7 so retrieval reads only what ingestion publishes). On 2026-12-27 the owner
accepted every step 7 lean and chose to include A1-A7.

## Decision
- **D-7a, D-7b:** text, Markdown and PDF text layers only; one outbox **lease** consumer runs every stage in order and
  records the stage on a job row (departs from the MBD's per-stage queues).
- **D-7c, D-7d:** chunks are written under a new **index version**; one row per document holds the active-version
  pointer; the switch (count check, pointer, old versions deleted, `indexed` published) is one short transaction. A
  fence (`latest_attempt` and a `deleted` tombstone, under the state row's lock) guards every write (departs from
  §9.4.2's `is_active` flag per chunk).
- **D-7e:** a delete is one short transaction; an hourly sweep removes leftovers.
- **D-7f:** parsing and chunking run in a fresh child process per document: JSON both ways (never pickle), no `EURUS_*`
  environment, a wall clock of 120 s + 30 s per MB (at most 600 s), a 1,536 MiB memory limit on Linux, 2 at a time.
- **D-7g, D-7h, D-7i:** pypdfium2 only for PDF; markdown-it-py for Markdown; strict UTF-8 text without heading guesses.
- **D-7j:** permanent failures answer `failed` at once; transient ones are retried, and the last delivery attempt
  answers `failed` with the transient code; a parse timeout or crash is permanent the second time.
- **D-7k:** our codes are `EUR-ING-1001…1019` and `1404` (the MBD defines a range, no codes).
- **D-7l, D-7m, D-7n:** the MBD's structure chunker (512/64/50, tables to 1,024), chunks may span pages; the gateway's
  token estimate behind one function until step 11 (departs from §9.7's `o200k_base` for now); a small sentence rule
  set instead of pySBD.
- **D-7o:** the dataset's embedding lock lives in ingestion's `dataset_embedding_spaces` until the control plane has
  dataset settings (departs from §9.9).
- **D-7p, superseded by D-8b A6:** ingestion, as the table's owner, builds each space's partial HNSW index when the
  space is created (`CREATE INDEX CONCURRENTLY`), with the exact shape step 8's query will use.
- **D-7q, D-7r:** vectors reused by content hash within a tenant and space; `english` or `simple` keyword
  configuration by a stop-word test, per document.
- **D-7s:** read-only routes (jobs, chunks, processing log) for OrgAdmin, Admin and DatasetAdmin.
- **D-7t:** an AI-side read-only `ObjectStore`, and one shared `objects` volume in both compose files (control writes,
  the AI worker reads); this also fixes the deployed control plane keeping files inside its container.
- **D-7u:** limits of 2,000 pages, 8 M characters, 5,000 chunks, a run limit of 1,200 s that must stay below the
  control plane's stuck timeout (checked at start-up).
- **D-7v:** the migration creates the `vector` extension when it may, and otherwise stops with the exact statement an
  administrator must run.
- **D-7w:** the fetch step re-checks the real bytes (archives, executables, scripts, type mismatch) and has a malware
  scanner slot that fails closed; no engine yet.
- **D-8b (A1-A7):** a title on the state row; `v_retrieval_chunks_v1`, `v_retrieval_vectors_v1` and
  `v_retrieval_datasets_v1` for retrieval; recall and precision floors on each embedding space; the HNSW index built
  by ingestion; and the chunk view decides visibility by the pointer, so a document stays searchable while re-indexed.

## Consequences
- Retrieval (step 8) reads three views and never an ingestion table; the rules "active version only" and "never a
  deleted document" live in one place.
- A crash, a lost lease or a redelivery costs at most the unfinished batches: ids are deterministic and vectors reused.
- Documents embedded by `local` stay in their own space; step 11 must re-embed them for a real model.
- The parse child costs about 0.3-0.6 s per document to start (it imports the AI package); acceptable against the
  90 s target, and the first thing to trim if many small files arrive at once.
- Revisit the single consumer when one stage (OCR, summaries) needs its own concurrency or machines.

## Alternatives considered
- Per-stage queues and an orchestrator (MBD): more moving parts than the pilot needs; the stage names match, so
  splitting later is mechanical.
- `is_active` per chunk: a switch that updates every chunk row, and no natural place for the fence.
- Parsing in the chassis process pool: a stuck parse cannot be killed there.
- Docling or a pypdf fallback: slower by orders of magnitude, or a second engine with its own bugs.
- Codes in the MBD's 0001-0999 range: the control plane already uses `EUR-ING-1000`; the MBD defines no codes.
