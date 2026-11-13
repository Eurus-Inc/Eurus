# Eurus — Build Plan (simplified, one service at a time)

*Version 0.2 · 2026-11-13 · Companion to the Master Build Document (MBD v1.0) and the Build Guide. Version 0.1 was a 13-week calendar; this version replaces it with ordered, individually reviewed steps.*

## 1. What this plan is

The MBD plans the full product over 86 weeks with 58–77 people. This plan delivers a **working demo of every headline capability, built by one person directing AI coding agents, one service at a time, with a review after every step**.

| Setting | Value |
|---|---|
| Builder | One person plus AI coding agents |
| Goal | Every headline claim can be shown working end to end. Demo-grade, not production-hardened. |
| Pace | Set by review, not by a calendar. A step is one service on its own branch and pull request; the next step starts only after the previous one is reviewed (section 6). |
| Source of truth | The MBD stays the specification. This plan only decides what is built now, what is simplified and what waits. |

**The three simplifications that keep this buildable by one person**

1. **Two backends instead of 19 services.** The 19 services become 19 modules inside two applications. Module boundaries, API paths and data ownership stay exactly as the MBD defines them, so any module can be split out into its own service later without redesign.
2. **Fewer infrastructure parts.** One PostgreSQL replaces MongoDB and the message broker. Docker Compose replaces Kubernetes for daily work. Off-the-shelf tools replace custom platform components.
3. **Depth is cut, breadth is kept.** Every capability exists, each with one or two real paths through it rather than every option the MBD lists.

## 2. What "done" means (the end of the whole plan)

A scripted demo, run on a clean machine from one command, shows each of these:

| # | Claim | What the demo shows |
|---|---|---|
| 1 | Multi-tenant and secure | Two organizations sign in; neither can see the other's data. An automated isolation test proves it. |
| 2 | Conversational Solution | Upload documents, ask a question, get a streamed answer with clickable citations, from a chosen persona. |
| 3 | Beyond RAG | A question that needs relationships or table data is answered through the knowledge graph or text-to-SQL, and plain vector search visibly fails on it. |
| 4 | DDE framework | A Domain Pack is authored, validated, published and bound to a dataset; answers change to use its ontology and glossary. |
| 5 | Multiple LLMs | The same assistant answers on GPT, Claude, Gemini and Llama by changing one route setting. |
| 6 | Minimises hallucinations | An unanswerable question is refused; an unsupported claim is caught by the groundedness check; evaluation scores are shown. |
| 7 | Governance | Guard checks block a prompt injection and redact personal data; the audit log shows who did what, with a verifiable hash chain. |
| 8 | Agentic Solution | A workflow is drafted from a plain-English description, edited in the studio, run, paused for human approval, and completes a ticket action. |
| 9 | Classification and routing | An incoming request is classified and routed to the right queue or workflow. |
| 10 | Channels and hand-off | The same assistant works in the web app, an embedded widget and Teams; a conversation hands off to a live agent. |
| 11 | Hybrid deployment | The same images run as cloud SaaS, as a hybrid split (data stays on a second machine), and fully offline with a local Llama model. |

## 3. Simplified architecture

### 3.1 Deployables

| Deployable | Tech | Contains | Runs as |
|---|---|---|---|
| `eurus-control` | TypeScript, NestJS | 10 control-plane modules (table 3.2) | 1 API process |
| `eurus-ai` | Python 3.12, FastAPI | 9 AI-plane modules (table 3.2) | 1 API process + 1 worker process (same image, `EURUS_AI_ROLE=api` or `worker`) |
| `eurus-web` | React 19, Vite | Chat, admin, data, assistant, governance, analytics, Workflow Studio, live-agent desk. The widget is a second build target of the same code. | Static site |
| `eurus-teams-app` | Microsoft 365 Agents SDK | Thin Teams channel that calls the chat API | 1 small process |

```mermaid
flowchart LR
    WEB["eurus-web + widget"] --> PROXY["Reverse proxy (Caddy)"]
    TEAMS["eurus-teams-app"] --> PROXY
    PROXY --> CTRL["eurus-control<br/>NestJS, 10 modules"]
    PROXY --> AI["eurus-ai api<br/>FastAPI, 9 modules"]
    AI --- WRK["eurus-ai worker<br/>ingestion, graph build, runs, evals"]
    CTRL --> PG[("PostgreSQL + pgvector")]
    AI --> PG
    WRK --> PG
    AI --> NEO[("Neo4j")]
    AI --> RED[("Redis")]
    CTRL --> RED
    WRK --> OBJ[("MinIO object storage")]
    AI --> LLM["GPT, Claude, Gemini, Llama"]
    WRK --> EXT["Enterprise systems via MCP tools"]
    KC["Keycloak"] --- PROXY
```

### 3.2 Modules (the MBD's 19 services)

Each module keeps its MBD name, API prefix and tables. A module may call another module only through that module's public interface; a lint rule fails the build otherwise. This is what keeps a later split cheap.

| App | Module | MBD service | Spec | Steps (section 5) |
|---|---|---|---|---|
| control | `tenant` | eurus-tenant-service | §6.1 | 1, 2 |
| control | `identity` | eurus-identity-service | §6.2, §16 | 2, 12 |
| control | `dataset` | eurus-dataset-service | §6.3 | 3 |
| control | `assistant` | eurus-assistant-service | §6.4, §13, §17.2 | 13 |
| control | `conversation` | eurus-conversation-service | §6.5, §17.4 | 4 |
| control | `governance` | eurus-governance-service | §6.9, §15 | 20 |
| control | `notification` | eurus-notification-service | §6.8 | 21 |
| control | `analytics` | eurus-analytics-service | §6.7 | 22 |
| control | `liveagent` | eurus-liveagent-service | §6.6, §17.11 | 23 |
| control | `workflow` | eurus-workflow-service | §6.10, §18.4 | 26 |
| ai | `gateway` | eurus-model-gateway | §6.15, §12 | 6, 11 |
| ai | `ingestion` | eurus-ingestion-service | §6.11, §9 | 7 |
| ai | `retrieval` | eurus-retrieval-service | §6.13, §10 | 8 |
| ai | `orchestrator` | eurus-orchestrator-service | §6.14, §17.5 | 9, 14 |
| ai | `guardrails` | eurus-guardrails-service | §6.16, §15.2 | 15 |
| ai | `evaluation` | eurus-evaluation-service | §6.19, §14 | 16 |
| ai | `knowledge` | eurus-knowledge-service | §6.12, §7, §8 | 18, 19 |
| ai | `agentruntime` | eurus-agent-runtime | §6.17, §18.5 | 27 |
| ai | `connectorhub` | eurus-connector-hub | §6.18, §19 | 28 |

### 3.3 Infrastructure: MBD choice versus this plan

| Concern | MBD | This plan | Why it is safe |
|---|---|---|---|
| Compute | Kubernetes, Helm, Argo CD, KEDA | Docker Compose daily; one Helm chart in the deployment-mode step (step 29) | Same container images either way |
| Operational store | MongoDB, one database per tenant | PostgreSQL JSONB tables in the per-tenant schema | Access goes through repositories; a Mongo implementation can be added later |
| Knowledge store | PostgreSQL + pgvector, schema per tenant, row-level security | Same | Kept as specified |
| Graph | Neo4j Enterprise, one database per tenant | Neo4j Community with a mandatory `tenantId` property | This is the fallback the Build Guide already documents |
| Messaging | Service Bus or RabbitMQ, outbox, CloudEvents | Outbox table in PostgreSQL, polled by the worker; CloudEvents envelope kept | The broker sits behind an abstraction; event names and payloads do not change |
| Identity | Entra External ID, federation, Eurus STS | Keycloak (the MBD's on-prem choice) for every mode; a minimal token exchange for external users | One identity provider that also works offline |
| Authorization | OPA sidecars with per-tenant bundles | Role and resource checks in a shared guard in code, using the same role names | Policies can move to OPA later without API change |
| API edge | Envoy Gateway | Caddy reverse proxy; JWT validated in each app's chassis | Tenant still comes only from the token |
| Guardrails | Presidio, Azure Prompt Shields, Llama Guard | Presidio for personal data; a `classify` model call for injection and moderation | Same six checkpoints, simpler detectors |
| Observability | OpenTelemetry, Azure Monitor, Grafana, Langfuse | OpenTelemetry traces + self-hosted Langfuse only | Enough to show a trace and cost per turn |
| Settings and flags | 895 settings, flagd | About 60 settings in a versioned table; flags as settings | The scope and versioning model is kept |
| Infrastructure as code, CI/CD | Pulumi, Azure DevOps, signing, SBOM | GitHub Actions: lint, tests, isolation test, evaluation smoke run | Supply-chain controls are production concerns |
| Hybrid tunnel | Custom Go `eurus-dataplane-agent` | Off-the-shelf outbound-only tunnel (WireGuard or similar) | Demonstrates the placement rule without the custom agent |

### 3.4 Rules kept from the MBD, without exception

These are cheap to keep now and expensive to retrofit:

- The tenant comes only from the validated token. Every repository takes a tenant context.
- Every model call goes through the `gateway` module, by model class. No other module imports a provider SDK.
- Every user-visible answer passes the guard checkpoints, and grounding rules live in a prompt layer tenants cannot override.
- Every table has exactly one owning module.
- API paths, error format, event names and ID conventions follow the Build Guide §1.5.
- Destructive tool actions always need human approval.

## 4. Scope

### 4.1 In scope

| Area | Included |
|---|---|
| Tenancy and identity | Organization provisioning, sign-in, invitations, the nine MBD roles, external-user token |
| Datasets and ingestion | Upload, web URL, pasted text; PDF, DOCX, PPTX, XLSX/CSV, HTML; OCR through the `ocr`/`vision` model class; chunking, embeddings, document summaries |
| Retrieval | Vector + lexical + graph + text-to-SQL channels, weighted fusion, re-rank, access filtering |
| Answering | Turn pipeline with query rewrite, intent, clarification, abstention, SSE streaming, citations, chart answers, regenerate, feedback |
| Assistants | Persona schema, six persona templates, layered prompt registry, playground, versioning |
| Models | Four adapters (OpenAI, Anthropic, Gemini, OpenAI-compatible for Llama), model classes, per-tenant routes, failover, usage ledger, budgets, bring-your-own-key by reference |
| DDE | Domain Pack format, validation, publish, bind; two starter packs |
| Knowledge graph | Core ontology, ontology-guided extraction, basic entity resolution, graph retrieval, graph explorer screen |
| Quality | Groundedness judge, citation enforcement, golden sets, offline evaluation runs, a publish gate |
| Governance | Six guard checkpoints, hash-chained audit, policy settings, approvals, answer provenance record |
| Agentic | EWF schema and validator, compile to LangGraph, checkpoints, human approval, Workflow Studio, AI-drafted workflows, JSONata generation, classification cascade, routing tables |
| Tools and connectors | MCP tool server with HTTP/OpenAPI, email and one ITSM tool; knowledge connectors for web crawl, SharePoint/OneDrive and Confluence |
| Channels | Web app, embeddable widget, Teams, API, live-agent desk over WebSocket |
| Analytics | One organization dashboard: usage, cost, feedback, unanswered questions |
| Deployment | M1 (Compose or Helm), M3 hybrid split demo, M4 offline demo with local Llama. M2 is the same stack with one tenant. |

### 4.2 Deferred until after this plan

| Deferred | MBD reference |
|---|---|
| Legacy migration, compatibility facade, dual-run | §29, §21.16 |
| Splitting modules into separate services; Kubernetes autoscaling | §5, §23 |
| MongoDB, a real message broker, Neo4j database per tenant, OPA | §20, ADR-004/006/009/013 |
| Performance targets, load tests, SLOs, on-call, runbooks, disaster recovery | §4, §25, §26.6 |
| Penetration test, supply-chain signing, WORM audit export, compliance mapping | §16.14, §24.4, §15.17 |
| Accessibility audit, translations and right-to-left, white-label theming | §22.17–§22.19 |
| SSO federation per tenant, SCIM, enterprise key vaults | §16.2 |
| Remaining connectors, scheduled reports, public SDKs, marketplace | §19, §28.3.4 |
| M2 on AWS/GCP, custom data-plane agent, signed offline bundles | §23.10–§23.11 |
| The other ~830 settings and the full 276-requirement acceptance suite | §27, §33 |

## 5. Build order

Steps, not weeks. **One step is one service (or one chassis area), on its own branch and pull request.** Nothing starts until the
previous step has been reviewed (section 6). There are no calendar dates: the pace follows the reviews. Numbers after step 17 may
be reordered as we learn; the rule that a step is one service does not change.

### 5.1 Steps 1–10: the first core slice

The code for these exists and works (one large branch, archived as the tag `archive/core-walking-skeleton`). It is being split into
ten single-service steps, in dependency order, so each can be reviewed alone. Steps 1–4 are the control plane (TypeScript), 5–9 the AI
plane (Python), 10 joins them.

| Step | Service | Delivers |
|---|---|---|
| 1 | `control` chassis | Config, ids, error format, validation, pagination, tenant-schema database access, migrations, health, CI with a PostgreSQL service |
| 2 | `control` tenant and token validation | Token checks (signature, issuer, audience, expiry, tenant claims), organization creation with a schema per tenant |
| 3 | `control` dataset | Datasets, single-step upload with de-duplication, outbox, object store, dead-lettering of failing events |
| 4 | `control` conversation | Conversations and messages, owner-only access, the internal message-append API |
| 5 | `ai` chassis | The Python twin of steps 1–3: settings, database, tenant schema, outbox, token validation, API and worker entry points |
| 6 | `ai` gateway | Model classes and the offline `local` provider that lets everything be tested without keys |
| 7 | `ai` ingestion | Parse (text, Markdown, PDF), chunk, embed, store, announce; failure outcomes |
| 8 | `ai` retrieval | Vector and keyword search fused by rank, filtered by tenant and dataset |
| 9 | `ai` orchestrator | Grounded prompt, streamed answer with citations, no-answer rule, per-stage timings |
| 10 | End to end | Development tokens and the script that runs the real processes together |

### 5.2 Steps 11–17: the rest of the Conversational core

| Step | Service | Delivers |
|---|---|---|
| 11 | `ai` gateway, real providers | Anthropic adapter, then OpenAI; routes, failover, usage ledger, spend cap |
| 12 | `control` identity | Keycloak sign-in replacing the development tokens |
| 13 | `control` assistant | Assistants and personas, prompt registry, persona templates |
| 14 | `ai` orchestrator, stages | History in the prompt, query rewrite, intent and clarification, regenerate, feedback |
| 15 | `ai` guardrails | Personal-data redaction, injection defence, moderation, the six checkpoints |
| 16 | `ai` evaluation | Golden sets, groundedness judge, publish gate |
| 17 | `web` | Chat screen with streaming and citations, data console, minimal admin |

### 5.3 After the Conversational core

| Step | Service | Delivers |
|---|---|---|
| 18 | `ai` knowledge, domain packs | Domain Pack format, validation, publish and bind, structured tables, text-to-SQL |
| 19 | `ai` knowledge, graph | Core ontology, extraction, entity resolution, graph retrieval, graph explorer |
| 20 | `control` governance | Hash-chained audit log, policies, approvals, answer provenance |
| 21 | `control` notification | Email, in-app and webhook notifications |
| 22 | `control` analytics | Organization dashboard: usage, cost, feedback, unanswered questions |
| 23 | `control` liveagent | Hand-off to a human, queues, live sessions |
| 24 | Channel: widget | Embeddable assistant |
| 25 | Channel: Teams | Teams app |
| 26 | `control` workflow | EWF schema and validator, tool registry, AI-drafted workflows, classification and routing tables |
| 27 | `ai` agentruntime | Compile to LangGraph, checkpointed runs, human approval |
| 28 | `ai` connectorhub | MCP tool server, knowledge connectors |
| 29 | Deployment modes | Helm chart, hybrid split demo, offline run with local Llama |

### 5.4 Checkpoints

A checkpoint is a demo you can run, reached when its last step is merged.

| After step | You can show | Claims from section 2 |
|---|---|---|
| 4 | The control plane on its own: organizations, datasets, uploads, conversations, with isolation tests | 1 (isolation) |
| 10 | The walking skeleton: `make e2e` uploads a document, indexes it, answers with a citation, stores the turn | 1, 2 (offline provider) |
| 17 | The Conversational core with real models, sign-in, personas, guard checks and a chat screen | 1, 2, 5 (partly), 6, 7 (partly) |
| 25 | Knowledge graph, governance, live agent and channels added | 3, 4, 7, 10 |
| 29 | Everything, including agentic workflows and the three deployment modes | all 11 |

## 6. How one person builds this with AI agents: one service at a time

The limiting resource is your review time. These are rules, not suggestions.

1. **One service per step.** One branch (`step/NN-name`) and one pull request per step. Never two services in one step.
2. **Review gate.** I build the step on its branch, run its tests, and leave the changes **uncommitted** in your working tree. I stop and
   give a short walkthrough: what it does, what it does not do, which files to read first, test results. You review in your editor's diff.
3. **Then the pull request.** When you approve (or after I fix what you ask), I commit under your name, push, and give you the link. You merge.
4. **I never start the next step on my own.** Only after you say the previous one is approved or merged.
5. **Contract first.** Before a service is built, its endpoints and schemas (MBD §21, App. B) go into `contracts/`. Code and tests follow the contract.
6. **Spec slices.** The MBD is too large to read whole. Each service has a `specs/<module>.md` of a few hundred lines, stating what is in scope.
7. **Tests are the review.** Each step ships its own tests, including a cross-tenant check where data is involved. The end-to-end run (`make e2e`) joins in from step 10.
8. **Agents help with reading, not with building several things at once.** Parallel agents are used for read-only work (slicing specs, an independent review of a step), never to build two services in the same step.
9. **You own five things.** The contracts, the data model, the module boundaries, the prompts and the demo script.
10. **Stacked pull requests.** While earlier steps are still waiting for review, a step's pull request is based on the previous step's branch, so GitHub shows only that step's changes. When the previous step merges, the base is changed to `main`.
11. No co-author line or AI attribution in commits or pull request text.

**Repository layout**

```
eurus/
  apps/control/src/modules/<module>/     # NestJS
  apps/ai/eurus_ai/modules/<module>/     # FastAPI
  apps/web/                              # React; widget is a second entry point
  apps/teams/
  contracts/                             # OpenAPI, JSON Schema, event schemas
  specs/                                 # per-module slices of the MBD
  packs/                                 # starter Domain Packs
  evals/                                 # golden sets
  deploy/compose/  deploy/helm/
```

## 7. Risks and what to cut first

| Risk | Signal | Response |
|---|---|---|
| Review is the bottleneck, so the pace slips | A finished step waits for review for more than a few days | Do nothing new; shrink the next step, or review together in one sitting |
| Knowledge-graph answer quality is poor | Step 19: no gain over vector-only on the golden set | Narrow the demo to one starter pack and a curated corpus |
| Workflow drafting produces invalid workflows | Step 26: under half of drafts validate | Constrain drafting to a template library plus parameter filling |
| Offline Llama quality or hardware limits | Step 29: answers unusable on local hardware | Demo with a smaller corpus; keep the claim to "runs offline" |
| Teams app setup and tenant approval delays | No Teams test tenant before step 24 | Request the tenant before step 24; fall back to the widget for the channel demo |
| Model spend | Evaluation and extraction runs grow | Set a monthly cap in the gateway at step 11; use `chat.fast` for extraction |
| A review edit to an early step | Later steps copy code from it | One step is in flight at a time, so later steps are cut from the reviewed tip; nothing needs rebasing |

**Cut order if scope must shrink**, least damaging first: Teams (step 25), the Confluence and SharePoint connectors (28), analytics (22), the second starter pack (18), the hybrid split demo (29). Do not cut the isolation tests, the gateway rule, the guard checkpoints or the audit log.

## 8. What this plan does not give you

- **Not production-ready.** No load testing, security testing, disaster recovery or operational readiness. Do not put customer data on it.
- **Not the MBD's architecture at scale.** Two applications and one PostgreSQL will not carry the MBD's design load. The module boundaries make the later split mechanical, but it is still work.
- **Not legacy parity.** No legacy tenant is migrated, and parity with the legacy system is not tested.
- **A realistic path to production** after the last step is the MBD's own plan, entered at roughly its week 10 with the walking skeleton, contracts and most module logic already in place.

## 9. Decisions needed, and before which step

| Needed before | Decision | Recommended default |
|---|---|---|
| Step 11 | Model provider accounts and keys | Anthropic first, then OpenAI; Gemini and a local Llama (through an OpenAI-compatible server) as later gateway work |
| Step 11 | Monthly model spend cap for the build | Set one before the first real provider call; the MBD suggests USD 15,000 for a full team, far more than a solo build needs |
| Step 12 | Keycloak locally | The container image is about 500 MB; confirm there is disk space first |
| Step 18 | Starter Domain Packs and a demo corpus | Pick two of the MBD's four starter packs (§7.10) |
| Step 24 | Microsoft 365 developer tenant for Teams | Request it before step 24; approval can be slow |
| Step 27 | ITSM system for the agentic demo | A ServiceNow developer instance or Jira Service Management free tier |
| Step 29 | Second machine for the hybrid and offline demos | Any machine able to run the Compose stack; a GPU helps for local Llama |
| Before the first deployment | Where `dev`, `civic` and `prod` run | Not decided; deployed environments also need token keys and an issuer configured (see `docs/DEPLOYMENT.md`) |
