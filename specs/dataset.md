# Spec slice: dataset

**App:** `apps/control` · **MBD service:** `eurus-dataset-service` · **Source:** MBD §6.3, §21.13, §20 · **Step:** 3

## API prefixes owned
- `/api/v1/datasets`

## In scope (step 3)
| Method | Path | Role | Result |
|---|---|---|---|
| POST | `/api/v1/datasets` | Admin, OrgAdmin, DatasetAdmin | `{name, description?}` → 201 `Dataset` |
| GET | `/api/v1/datasets` | any tenant role | cursor page of datasets |
| GET | `/api/v1/datasets/{datasetId}` | any tenant role | `Dataset` with document counts by status |
| DELETE | `/api/v1/datasets/{datasetId}` | Admin, OrgAdmin, DatasetAdmin | 204; 409 `EUR-API-0409` while the dataset still has documents |
| POST | `/api/v1/datasets/{datasetId}/documents` | Admin, OrgAdmin, DatasetAdmin | **Simplification:** single-step upload, raw request body, `Content-Type` = media type, `?name=<file name>`, max 20 MB → 202 `Document` (`status: "indexing"`). Replaces the MBD's upload-session and commit flow (§21.13); restored when pre-signed URLs exist. |
| GET | `/api/v1/datasets/{datasetId}/documents` | any tenant role | cursor page of `Document` |
| GET | `/api/v1/datasets/{datasetId}/documents/{documentId}` | any tenant role | `Document` |
| DELETE | `/api/v1/datasets/{datasetId}/documents/{documentId}` | Admin, OrgAdmin, DatasetAdmin | 204; removes the row and the stored file, publishes a deleted event |

Supported media types: `text/plain`, `text/markdown`, `application/pdf`. Others return 415 `EUR-DS-4151`.

Upload checks (step 3 upgrade, decision 0013):
- The file name is cleaned: control characters and path separators removed, spaces collapsed, cut to 200 bytes keeping the extension. Nothing usable left: 400.
- The extension must fit the media type (`.pdf`; `.txt .text .log .csv`; `.md .markdown`): otherwise 415 `EUR-DS-4151`.
- The first bytes must match the media type (a PDF starts with `%PDF-`; text is valid UTF-8 with no NUL byte): otherwise 415 `EUR-DS-4152`. An empty body: 400.
- Per-organization limits on document count and stored bytes (`EURUS_CONTROL_TENANT_MAX_DOCUMENTS`, default 1000; `EURUS_CONTROL_TENANT_MAX_BYTES`, default 1 GiB): 409 `EUR-DS-4091`, naming the limit. They are counted under a per-tenant lock inside the upload transaction, so concurrent uploads cannot both slip under the limit (fail closed).

## Behaviour
- Upload first writes the file to the object store (`EURUS_PLATFORM_OBJECT_DIR`, local-disk adapter behind an interface; S3-compatible adapter later). Then **one transaction** inserts the `documents` row (`status = indexing`, `attempt = 1`, SHA-256 checksum) and the outbox event `eurus.dataset.document.uploaded.v1`. Only the row and the event commit together; the file is compensated: if the transaction fails, the file is removed, but only after checking on a fresh connection that no row points at it (if the commit reply was lost, the row may exist after all). When in doubt the file is kept, and the orphan sweep decides later.
- The same checksum twice in one dataset returns the existing document (200), not a duplicate. It keeps its original title even if the second upload used another name. A document that failed indexing is retried by uploading it again (202) as a **new attempt** (`attempt + 1`).
- The module consumes `eurus.ingestion.document.indexed.v1` and `.failed.v1` and updates `documents.status` (`indexed`, `partially_indexed`, `failed`) and `chunk_count`, **only if the document is still `indexing` and on the attempt the result names**. Any other result is stale and ignored. A malformed result (missing ids or attempt) or an invalid org key is a permanent error and is parked at once.
- Outbox: see [`contracts/events/README.md`](../contracts/events/README.md). Events are written in the caller's transaction. Each consumer has one delivery row per event (`platform.outbox_deliveries`), claimed with `FOR UPDATE SKIP LOCKED`; the claim, the handler's writes and "applied" commit together. Transient failures back off (4 s doubling to 300 s) and are parked after 5 attempts; permanent ones are parked at once, so nothing blocks the events behind it. Parked deliveries are counted in the readiness details and retried with `npm run outbox:unpark`. Events every consumer has applied are deleted after 14 days.
- Stuck documents: a document still `indexing` 30 minutes after its last change is announced again as a new attempt; after 3 attempts it becomes `failed` with `EUR-DS-4081` (`EURUS_CONTROL_INDEXING_TIMEOUT_MINUTES`, `EURUS_CONTROL_MAX_INDEXING_ATTEMPTS`). Checked every minute, on one replica only (advisory lock).
- Orphan files: once a day, files under a tenant's prefix that are older than 1 hour and that no row points at are removed. If the tenant's rows cannot be read, its files are kept. A broken tenant never stops either sweep for the others.
- Access: every tenant role can read every dataset in its tenant. Dataset-level ACLs are deferred. A foreign or unknown id returns 404, never 403.
- Delete removes the database rows first, then the file (best effort). If the file removal fails, the delete still answers 204 and the orphan sweep removes the file later; a crash between the two can leave an orphan file, never a row pointing at a missing file.

## Deletion rules (binding for steps 7 and 8)
Deleting across bytes, rows and vectors is where most of the reference platforms lose data or leak it. These rules hold for every module that stores something derived from a document:
1. **Every delete names exact ids.** A delete is by `documentId` (or a list of them), never by a filter that could be empty. A delete call with an empty id list is an error, never "delete everything".
2. **Chunk ids are deterministic:** derived from `(documentId, attempt, n)`. Re-running an attempt overwrites its own chunks instead of adding copies, and the chunks of one attempt can be removed exactly.
3. **A late `indexed` for a deleted document re-announces the deletion** (`eurus.dataset.document.deleted.v1` again), so chunks written after the delete are removed too. Handling `deleted` twice must be harmless.
4. A consumer that deletes derived data (chunks, vectors) never swallows a store error: the event fails, is retried, and is parked if it keeps failing, so the gap is visible. (The original file is the one exception: the API delete logs a failed file removal and answers 204, because the orphan sweep is its safety net.)

## Data owned (schema `t_<orgKey>`)
`datasets(dataset_id uuid pk, name, description, status, created_by, created_at, updated_at)`;
`documents(document_id uuid pk, dataset_id fk, title, media_type, size_bytes, checksum_sha256, object_key, content_version, attempt, status, chunk_count, error_code, created_by, created_at, updated_at, unique(dataset_id, checksum_sha256))`. `attempt` was added by migration v2.
Platform tables added by the chassis for the outbox: `platform.outbox`, `platform.outbox_consumers`, `platform.outbox_deliveries` (and the retired `platform.inbox`, `platform.outbox_failures`, no longer written).

## Events
Publishes `eurus.dataset.document.uploaded.v1` {datasetId, documentId, contentVersion=1, attempt, docType, title, objectKey} and `eurus.dataset.document.deleted.v1` {datasetId, documentId}. (`title` and `objectKey` are a pilot addition: the worker has no service credential yet to read them from this module. Remove them when service tokens exist.) Consumes `eurus.ingestion.document.indexed.v1`, `eurus.ingestion.document.failed.v1`; both carry the `attempt` they answer. A test validates every published event, and the consumer's test input, against `contracts/events/`.

## Out of scope (deferred)
Upload sessions and pre-signed URLs, links and crawling, versioned settings, members and ACLs, domains, reprocess, batch operations, download URLs, stats.

## Acceptance checks
Create and list are tenant-scoped (tenant B never sees tenant A's datasets; a foreign id returns 404, not 403); uploading text moves the document to `indexed` once the worker has run; an unsupported type returns 415; oversize returns 413 (`EUR-API-0413`); identical bytes sent concurrently make one document, one file and one event; a failed document uploaded again is retried (202); delete removes row, file and emits an event; a poison event is parked at once and does not block later events; a stale result from an older attempt is ignored; a late `indexed` for a deleted document re-announces the deletion; a delete whose file removal fails still answers 204; a lost commit reply never deletes a referenced file; content that does not match its type gives 415 `EUR-DS-4152`; a stuck document is retried, then failed with `EUR-DS-4081`; old unreferenced files are swept; the document limit gives 409 `EUR-DS-4091`; every published event matches its contract.
