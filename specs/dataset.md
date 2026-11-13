# Spec slice: dataset
**App:** `apps/control` · **MBD service:** `eurus-dataset-service` · **Source:** MBD §6.3, §21.13, §20 · **First built:** W2

## API prefixes owned
- `/api/v1/datasets`

## In scope (slice 1)
| Method | Path | Role | Result |
|---|---|---|---|
| POST | `/api/v1/datasets` | Admin, OrgAdmin, DatasetAdmin | `{name, description?}` → 201 `Dataset` |
| GET | `/api/v1/datasets` | any tenant role | cursor page of datasets |
| GET | `/api/v1/datasets/{datasetId}` | any tenant role | `Dataset` with document counts by status |
| POST | `/api/v1/datasets/{datasetId}/documents` | Admin, OrgAdmin, DatasetAdmin | **Slice-1 simplification:** single-step upload, raw request body, `Content-Type` = media type, `?name=<file name>`, max 20 MB → 202 `Document` (`status: "indexing"`). Replaces the MBD's upload-session and commit flow (§21.13), restored when object storage (MinIO) is added. |
| GET | `/api/v1/datasets/{datasetId}/documents` | any tenant role | cursor page of `Document` |
| GET | `/api/v1/datasets/{datasetId}/documents/{documentId}` | any tenant role | `Document` |

Supported media types in slice 1: `text/plain`, `text/markdown`, `application/pdf`. Others return 415 `EUR-DS-4151`.

## Behaviour
- Upload stores the file in the object store (`EURUS_PLATFORM_OBJECT_DIR`, filesystem implementation behind an interface; MinIO later), inserts the `documents` row (`status = indexing`, SHA-256 checksum) and an outbox event `eurus.dataset.document.uploaded.v1` **in one transaction**.
- Uploading the same checksum twice into one dataset returns the existing document (200), not a duplicate.
- The module consumes `eurus.ingestion.document.indexed.v1` / `.failed.v1` and updates `documents.status` (`indexed`, `partially_indexed`, `failed`) and `chunk_count`.
- Access in slice 1: every tenant role can read every dataset in its tenant. Dataset-level ACLs are deferred.

## Data owned (schema `t_<orgKey>`)
`datasets(dataset_id uuid pk, name, description, status, created_by, created_at, updated_at)`;
`documents(document_id uuid pk, dataset_id fk, title, media_type, size_bytes, checksum_sha256, object_key, status, chunk_count, error_code, created_at, updated_at, unique(dataset_id, checksum_sha256))`.

## Events
Publishes `eurus.dataset.document.uploaded.v1` {datasetId, documentId, contentVersion=1, docType, title, objectKey}. (`title` and `objectKey` are a slice-1 addition to the MBD event: the worker has no service credential yet to read them from this module. Remove them when the Eurus STS issues service tokens.) Consumes `eurus.ingestion.document.indexed.v1`, `eurus.ingestion.document.failed.v1`.

## Out of scope (deferred)
Upload sessions and pre-signed URLs, links and crawling, versioned settings, members and ACLs, domains, delete and reprocess, batch operations, download URLs, stats.

## Acceptance checks
Create and list are tenant-scoped (tenant B never sees tenant A's datasets; a foreign id returns 404, not 403); uploading text moves the document to `indexed` once the worker has run; an unsupported type returns 415; oversize returns 413 (`EUR-API-0413`); identical bytes sent concurrently make one document, one file and one event; uploading a document that failed indexing again retries it (202).
