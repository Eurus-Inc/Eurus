# 0008. First core slice: what is simplified, and what replaces it
Status: accepted · Date: 2026-11-13 · Departs from MBD §9, §12, §16, §20, §21 in the ways listed

## Context
The first slice proves the spine end to end (upload, index, retrieve, stream a cited answer, store the turn) on a laptop
with no provider keys and no identity server. Several MBD mechanisms are replaced by smaller ones that keep the same
interfaces, so they can be swapped without changing callers.

## Decision
| Area | Slice 1 | Replaced when |
|---|---|---|
| Sign-in | Tokens minted by `tools/dev-token.mjs` (ES256, key in `.dev-keys/`). The apps validate them through the production path: signature, issuer, audience, expiry, `eurus.tid`/`eurus.oid`, and an active-org check. A JWKS URL is already supported for Keycloak. | Keycloak sign-in (week 1 of the plan) |
| Model | `local` provider: offline, deterministic hashed embeddings (256 dimensions) and an extractive "answer" that quotes the best-matching sentences. Not a language model; it exists to test the pipeline without keys and to give evaluation a stable baseline. | Real adapters in the gateway (next slice) |
| Upload | One request, raw body, files up to 20 MB, stored on a shared filesystem directory | Upload sessions with pre-signed URLs and MinIO (week 11) |
| Event data | `eurus.dataset.document.uploaded.v1` also carries `title` and `objectKey`, because the worker has no service credential to look them up | The Eurus STS issues service tokens |
| Vector search | Untyped `vector` column, exact cosine scan (no index) | Real providers fix the dimensions; add HNSW per embedding space |
| Tokens in chunking | Words × 1.3 | A real tokenizer arrives with the real providers |
| Messaging | Outbox and inbox tables in PostgreSQL, polled; per-event transactions; a failing event is retried up to 5 times, then marked dead for that consumer (last error kept in `platform.outbox_failures`); there is no replay tooling yet. Parse, embed and fetch failures are a normal `failed` outcome and are not retried. The event schemas in `contracts/events` describe the CloudEvents envelope, but the outbox table stores only `org_key`, `type`, `subject` and `data` for now | Real broker, DLQ and retry ladder (ADR-0003) |
| AI-plane tables | Created lazily per tenant by the AI app (the control plane creates the schema but does not know these tables) | Per-service migration jobs |
| Platform tables | `platform.orgs`, `outbox`, `inbox` are created by whichever app starts first; the SQL exists in both apps, and `tools/platform-sql.test.mjs` fails if the copies differ | A single migration owner |
| Chat history | Single-turn: the prompt does not include earlier messages | Orchestrator stages (week 4) |

## Consequences
The slice is fully testable offline and in CI. Each row names the trigger for replacing it, so none is forgotten.
The local provider's answers can include a second, less relevant sentence; that is the provider, not the pipeline.
Deployed environments cannot yet verify tokens (no key or issuer configured in the deploy Compose file); this must be
settled before the first deployment.

## Alternatives considered
- Build Keycloak and a real provider first: adds heavy images and keys before the pipeline is proven.
- Mock the other service in every test: the end-to-end script runs the real processes instead, so integration breaks are caught.
