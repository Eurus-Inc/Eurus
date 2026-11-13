# Eurus

Eurus is a multi-tenant Generative-AI platform with two solution lines on one core:

- **Conversational Solution:** persona-based assistants that answer from enterprise knowledge with citations.
- **Agentic Solution:** AI-designed workflows with human approval, classification and routing.

This repository is the monorepo for the 90-day build described in [docs/BUILD-PLAN.md](docs/BUILD-PLAN.md).
Start at [docs/README.md](docs/README.md) for architecture, decisions and progress.
The full specification is the Master Build Document (MBD), kept outside this repository.

> **Status: first core slice working.** Upload a document, the worker indexes it, ask a question, get a streamed
> answer with citations, and the turn is stored. It runs offline with a test model provider; there is no real model
> provider, sign-in server or web screen yet. See [docs/PROGRESS.md](docs/PROGRESS.md).

## Layout

| Path | What it is |
|---|---|
| `apps/control` | Control plane. TypeScript, NestJS on Fastify. 10 modules. |
| `apps/ai` | AI plane. Python 3.12, FastAPI. 9 modules. One image, two roles: `api` and `worker`. |
| `apps/web` | Web app and embeddable widget. React 19, Vite, two entry points. |
| `apps/teams` | Microsoft Teams channel (placeholder). |
| `contracts` | OpenAPI, JSON Schemas, event schemas, error codes. Written before the code. |
| `specs` | One slice of the MBD per module: what to build and what to defer. |
| `packs` | Starter Domain Packs (empty until week 6). |
| `evals` | Golden evaluation sets (empty until week 3). |
| `deploy/compose` | Local stack (PostgreSQL with pgvector, Neo4j, Redis, MinIO, Keycloak) and the stack for deployed environments. |
| `deploy/helm` | Helm chart (placeholder until week 12). |
| `tools` | Repository checks. |

The MBD's 19 services are the 19 modules. Each keeps its MBD name, API prefixes and data ownership,
so a module can later be split into its own service.

| App | Modules |
|---|---|
| `apps/control` | tenant, identity, dataset, assistant, conversation, governance, notification, analytics, liveagent, workflow |
| `apps/ai` | gateway, ingestion, retrieval, orchestrator, guardrails, evaluation, knowledge, agentruntime, connectorhub |

## Getting started

Requirements: Node.js 22 or later, [uv](https://docs.astral.sh/uv/), and Docker for the local stores.

```sh
make install     # npm install + uv sync
make test        # all tests
make check       # module boundaries + Python lint
make e2e         # the real processes together: upload, index, ask, cited answer (needs make deps-up)
make deps-up     # start PostgreSQL, Neo4j, Redis, MinIO, Keycloak
make control     # control plane on http://localhost:8080
make ai          # AI plane on http://localhost:8090
make worker      # AI worker (indexing)
make web         # web app on http://localhost:5173
```

`GET /healthz/ready` on either back end lists its modules and their status. Tests need PostgreSQL (`make vm-up`, then `make deps-up`).

Development tokens (until sign-in is built): `node tools/dev-token.mjs --platform`, or `--tid <orgKey> --oid <orgId> --roles OrgAdmin`.
Start the apps with `EURUS_PLATFORM_JWT_PUBLIC_KEY_FILE=.dev-keys/public.pem` and `EURUS_PLATFORM_OIDC_ISSUER=http://dev-issuer`.

## Environments and pipelines

Three environments: `dev` (every push to `main`), `civic` and `prod` (manual promotion of a tested image).
Setup, promotion and rollback are in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Rules that are never broken

1. **The tenant comes only from the validated token.** Repositories take a `TenantContext`, never a raw organization key.
2. **Every model call goes through the `gateway` module, by model class.** No other code imports a provider SDK.
3. **A module is imported only through its public entry point** (`index.ts` or `__init__.py`).
4. **Every table has exactly one owning module**, and only that module writes to it.
5. **Every user-visible answer passes the guard checkpoints.**
6. **Destructive tool actions always need human approval.**

Rules 2 and 3 are enforced by `npm run check:boundaries`, which runs in CI.

## How a module gets built

1. Fill in `specs/<module>.md` from the MBD sections it names.
2. Add its endpoints and schemas to `contracts/`.
3. Build it inside its module folder, with tests.
4. Set its `status` to `in_progress`, then `done`, in its info file.
