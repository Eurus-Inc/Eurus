# ingestion

Uploaded documents into searchable chunks: text, Markdown and PDF (text layer). Owns the chunk index.

| | |
|---|---|
| MBD service | `eurus-ingestion-service` |
| Specification | MBD §6.11, §9 |
| Spec slice | [`specs/ingestion.md`](../../../../../specs/ingestion.md) |
| Decision | [0017](../../../../../docs/decisions/0017-ingestion.md) |
| Steps | 7 (see docs/BUILD-PLAN.md, section 5) |
| Status | Built in step 7: consumers, parsers, chunker, embedding, storage, read-only API |

## How a document travels

1. The control plane stores the file and publishes `eurus.dataset.document.uploaded.v1`.
2. `pipeline.compute` (outbox lease path, no transaction open): begin run under the fence (`state.begin_run`), the
   dataset's embedding space (`spaces.py`), fetch with the key, size and content checks (`fetch.py`,
   `content_check.py`), parse and chunk in a killable child (`isolate.py` runs `child.py`), then embed and write one
   batch at a time under a new index version nobody reads yet (`embed.py`, `state.write_batch`).
3. `pipeline.apply` (the outbox's short transaction): the switch (`state.switch`) checks every chunk and vector is
   there, makes the version visible, deletes the others and publishes `indexed`; or `state.fail` publishes `failed`.
4. `eurus.dataset.document.deleted.v1` (short path): `state.delete_document` writes the tombstone and removes the rows.

Read first: `pipeline.py` (the order and the failure rules), then `state.py` (every SQL statement, the fence), then
`chunker.py` (the cutting rules).

## API prefixes owned

- `/api/v1/ingestion` (read-only: jobs, chunks, processing log)

## Rules

- Other modules import this module only through its public entry point (`__init__.py`). Retrieval reads only the
  views `v_retrieval_chunks_v1`, `v_retrieval_vectors_v1`, `v_retrieval_datasets_v1`.
- This module is the only writer of the tables it owns.
- `child.py` and everything it imports (parsers, cleaner, chunker, tokens) must stay free of the database, the outbox
  and the gateway: they run in the parse child, which holds no secrets.
- Never log or store document text outside `chunks`: the processing log has fixed messages and codes only.
