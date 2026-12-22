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

## Behaviour
- Upload stores the file in the object store (`EURUS_PLATFORM_OBJECT_DIR`, local-disk adapter behind an interface; Supabase Storage or R2 adapter later), inserts the `documents` row (`status = indexing`, SHA-256 checksum) and an outbox event `eurus.dataset.document.uploaded.v1` **in one transaction**.
- The same checksum twice in one dataset returns the existing document (200), not a duplicate. A document that failed indexing is retried by uploading it again (202).
- The module consumes `eurus.ingestion.document.indexed.v1` and `.failed.v1` and updates `documents.status` (`indexed`, `partially_indexed`, `failed`) and `chunk_count`.
- Outbox: events are written in the caller's transaction; consumers poll; each (consumer, event) pair runs once; after 5 failures an event is dead-lettered for that consumer (`platform.outbox_failures`) so it cannot block events behind it.
- Access: every tenant role can read every dataset in its tenant. Dataset-level ACLs are deferred. A foreign or unknown id returns 404, never 403.
- Delete removes the database rows first, then the file (best effort); a crash between the two can leave an orphan file, never a row pointing at a missing file.

## Data owned (schema `t_<orgKey>`)
`datasets(dataset_id uuid pk, name, description, status, created_by, created_at, updated_at)`;
`documents(document_id uuid pk, dataset_id fk, title, media_type, size_bytes, checksum_sha256, object_key, content_version, status, chunk_count, error_code, created_by, created_at, updated_at, unique(dataset_id, checksum_sha256))`.
Platform tables added by the chassis for the outbox: `platform.outbox`, `platform.inbox`, `platform.outbox_failures`.

## Events
Publishes `eurus.dataset.document.uploaded.v1` {datasetId, documentId, contentVersion=1, docType, title, objectKey} and `eurus.dataset.document.deleted.v1` {datasetId, documentId}. (`title` and `objectKey` are a pilot addition: the worker has no service credential yet to read them from this module. Remove them when service tokens exist.) Consumes `eurus.ingestion.document.indexed.v1`, `eurus.ingestion.document.failed.v1`.

## Out of scope (deferred)
Upload sessions and pre-signed URLs, links and crawling, versioned settings, members and ACLs, domains, reprocess, batch operations, download URLs, stats.

## Acceptance checks
Create and list are tenant-scoped (tenant B never sees tenant A's datasets; a foreign id returns 404, not 403); uploading text moves the document to `indexed` once the worker has run; an unsupported type returns 415; oversize returns 413 (`EUR-API-0413`); identical bytes sent concurrently make one document, one file and one event; a failed document uploaded again is retried (202); delete removes row, file and emits an event; a poison event is dead-lettered and does not block later events.
