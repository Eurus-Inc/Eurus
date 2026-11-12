# Eurus — 90-Day Build Plan (simplified)

*Version 0.1 · 2026-11-13 · Companion to the Master Build Document (MBD v1.0) and the Build Guide.*

## 1. What this plan is

The MBD plans the full product over 86 weeks with 58–77 people. This plan delivers a **working demo of every headline capability in 13 weeks, built by one person directing AI coding agents**.

| Setting | Value |
|---|---|
| Builder | One person plus AI coding agents |
| Goal at week 13 | Every headline claim can be shown working end to end. Demo-grade, not production-hardened. |
| Window | 13 weeks, Monday 2026-11-16 to Friday 2027-02-12 (assumed start; shift all dates together if it moves) |
| Source of truth | The MBD stays the specification. This plan only decides what is built now, what is simplified and what waits. |

**The three simplifications that make 13 weeks possible**

1. **Two backends instead of 19 services.** The 19 services become 19 modules inside two applications. Module boundaries, API paths and data ownership stay exactly as the MBD defines them, so any module can be split out into its own service later without redesign.
2. **Fewer infrastructure parts.** One PostgreSQL replaces MongoDB and the message broker. Docker Compose replaces Kubernetes for daily work. Off-the-shelf tools replace custom platform components.
3. **Depth is cut, breadth is kept.** Every capability exists, each with one or two real paths through it rather than every option the MBD lists.

## 2. What "done" means at week 13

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

| App | Module | MBD service | Spec | First built |
|---|---|---|---|---|
| control | `tenant` | eurus-tenant-service | §6.1 | W1 |
| control | `identity` | eurus-identity-service | §6.2, §16 | W1 |
| control | `dataset` | eurus-dataset-service | §6.3 | W2 |
| control | `assistant` | eurus-assistant-service | §6.4, §13, §17.2 | W4 |
| control | `conversation` | eurus-conversation-service | §6.5, §17.4 | W2 |
| control | `governance` | eurus-governance-service | §6.9, §15 | W2 (audit), W5 |
| control | `notification` | eurus-notification-service | §6.8 | W8 |
| control | `analytics` | eurus-analytics-service | §6.7 | W8 |
| control | `liveagent` | eurus-liveagent-service | §6.6, §17.11 | W8 |
| control | `workflow` | eurus-workflow-service | §6.10, §18.4 | W9 |
| ai | `gateway` | eurus-model-gateway | §6.15, §12 | W2, W3 |
| ai | `ingestion` | eurus-ingestion-service | §6.11, §9 | W2, W3 |
| ai | `retrieval` | eurus-retrieval-service | §6.13, §10 | W2, W3 |
| ai | `orchestrator` | eurus-orchestrator-service | §6.14, §17.5 | W2, W4 |
| ai | `guardrails` | eurus-guardrails-service | §6.16, §15.2 | W5 |
| ai | `evaluation` | eurus-evaluation-service | §6.19, §14 | W5 |
| ai | `knowledge` | eurus-knowledge-service | §6.12, §7, §8 | W6, W7 |
| ai | `agentruntime` | eurus-agent-runtime | §6.17, §18.5 | W9 |
| ai | `connectorhub` | eurus-connector-hub | §6.18, §19 | W9, W11 |

### 3.3 Infrastructure: MBD choice versus this plan

| Concern | MBD | 90-day plan | Why it is safe |
|---|---|---|---|
| Compute | Kubernetes, Helm, Argo CD, KEDA | Docker Compose daily; one Helm chart from W12 for the deployment-mode demos | Same container images either way |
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

### 4.1 Built in 13 weeks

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

### 4.2 Deferred until after week 13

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

## 5. Timeline

Six milestones, each a demo you can run. One theme per week keeps review manageable for one person.

```mermaid
gantt
    title Eurus 90-day build
    dateFormat YYYY-MM-DD
    axisFormat %d %b
    section Foundation
    W1 Foundations            :2026-11-16, 5d
    W2 Walking skeleton (M1)  :2026-11-23, 5d
    section Conversational
    W3 Models, ingestion, retrieval :2026-11-30, 5d
    W4 Assistants and turn pipeline (M2) :2026-12-07, 5d
    W5 Guardrails, audit, evaluation :2026-12-14, 5d
    section Knowledge
    W6 Domain Packs, structured data :2026-12-21, 5d
    W7 Knowledge graph (M3)   :2026-12-28, 5d
    section Enterprise
    W8 Channels, live agent, consoles :2027-01-04, 5d
    section Agentic
    W9 EWF, runtime, tools    :2027-01-11, 5d
    W10 Studio, AI design, routing (M4) :2027-01-18, 5d
    section Finish
    W11 Connectors, budgets, breadth :2027-01-25, 5d
    W12 Deployment modes (M5) :2027-02-01, 5d
    W13 Demo hardening (M6)   :2027-02-08, 5d
```

| Week | Dates | Build | Exit check |
|---|---|---|---|
| **W1** | 16–20 Nov | Monorepo, Compose stack (PostgreSQL, Neo4j, Redis, MinIO, Keycloak, Langfuse), shared chassis for both apps (auth, tenant context, errors, outbox, tracing), CI, agent instructions and spec slices | `docker compose up` gives two healthy apps; sign-in returns a token with a tenant claim |
| **W2** | 23–27 Nov | **Walking skeleton.** Create organization, create dataset, upload a PDF, parse, chunk, embed, vector search, streamed answer with citation, turn stored, audit rows written | **M1:** end-to-end test green; two-tenant isolation test green; one trace spans the whole turn |
| **W3** | 30 Nov–4 Dec | Gateway with four providers, model classes, routes, failover and usage ledger. More file types and OCR. Lexical channel, fusion, re-rank. | Same question answered on four providers; retrieval scores recorded on a first golden set |
| **W4** | 7–11 Dec | Assistants and persona schema, layered prompts, full turn pipeline (rewrite, intent, clarify, abstain), history, regenerate, feedback, chat and data console screens | **M2: Conversational MVP.** A persona answers multi-turn questions with citations and refuses what it cannot ground |
| **W5** | 14–18 Dec | Six guard checkpoints, personal-data redaction, injection defence, groundedness judge, hash-chained audit, evaluation module, publish gate | Injection attempt blocked; unsupported claim caught; an assistant cannot publish below the gate score |
| **W6** | 21–25 Dec | Domain Pack format, validator, publish and bind; one starter pack; structured table ingestion; text-to-SQL channel. Planned as a light week. | A table question is answered by a validated read-only query |
| **W7** | 28 Dec–1 Jan | Core ontology, extraction, entity resolution, graph retrieval channel fused into the turn, graph explorer, second starter pack | **M3: Beyond RAG.** Graph and structured questions beat vector-only on the golden set |
| **W8** | 4–8 Jan | Widget, Teams app, live-agent hand-off and desk, external users, six persona templates, analytics dashboard, admin and governance consoles | One assistant live on three channels; a chat is handed to a human with context |
| **W9** | 11–15 Jan | EWF schema and validator, compiler to LangGraph, checkpointed runs, human approval, tool registry, MCP tool server (HTTP/OpenAPI, email, one ITSM tool) | The MBD's IT-ticket example workflow (App. B2) runs, pauses for approval and resumes |
| **W10** | 18–22 Jan | Workflow Studio canvas, plain-English to workflow drafting, JSONata generation with validation, classification cascade, routing tables, run monitor | **M4: Agentic.** A described workflow is drafted, published by a human, triggered by a classified request and completed |
| **W11** | 25–29 Jan | Knowledge connectors (web crawl, SharePoint/OneDrive, Confluence), bring-your-own-key, budgets, chart answers, quick chat with temporary files, evaluation across providers | A connector sync feeds answers; a budget limit stops spend |
| **W12** | 1–5 Feb | Helm chart; M3 hybrid split on a second machine through an outbound-only tunnel; M4 offline run with local Llama, embeddings and guard model | **M5: Deployment modes.** The demo script passes in M1, M3 and M4 |
| **W13** | 8–12 Feb | Seed data and demo tenants, demo script for the 11 claims, bug fixing, README and operator notes, buffer | **M6: Final demo** from a clean machine with one command |

## 6. How one person builds this with AI agents

The limiting resource is your review and decision time, not typing speed. The method below protects it.

1. **Contract first.** Before a module is built, extract its endpoints and schemas from the MBD (§21, App. B) into OpenAPI and JSON Schema files in `contracts/`. Agents build against the contract, and tests check it.
2. **Spec slices.** The MBD is too large for an agent to read. For each module, cut the relevant sections (column "Spec" in table 3.2) into a `specs/<module>.md` file of a few hundred lines, and mark what is in scope for the 90 days.
3. **One module, one agent, one worktree.** Run independent modules in parallel in separate git worktrees. Good parallel pairs: W3 gateway and ingestion and retrieval; W8 widget and Teams and live agent; W9 runtime and tool server.
4. **Tests are the review.** Each module ships with contract tests and one end-to-end test. Three suites run on every change from W2: end-to-end journey, two-tenant isolation, golden-set evaluation.
5. **You own five things.** The contracts, the data model, the module boundaries, the prompts and the demo script. Agents own everything else.
6. **Weekly rhythm.** Monday: slice specs and contracts. Tuesday to Thursday: agents build, you review and integrate. Friday: run the milestone check and record what slipped.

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
| Review bottleneck: agents produce faster than one person can verify | A milestone check fails two Fridays in a row | Stop new modules; spend the week on tests and integration |
| Knowledge-graph answer quality is poor | W7 golden set shows no gain over vector-only | Narrow the demo to one starter pack and a curated corpus |
| Workflow drafting produces invalid workflows | Under half of drafts validate in W10 | Constrain drafting to a template library plus parameter filling |
| Offline Llama quality or hardware limits | W12 answers unusable on local hardware | Demo M4 with a smaller corpus; keep the claim to "runs offline" |
| Teams app setup and tenant approval delays | No Teams test tenant by W6 | Request the tenant in W1; fall back to the widget for the channel demo |
| Late December availability | W6 and W7 lose days | W6 is planned light; W13 is the buffer |
| Model spend | Evaluation and extraction runs grow | Set a monthly cap in the gateway from W3; use `chat.fast` for extraction |

**Cut order if the plan slips**, least damaging first: Teams app, Confluence and SharePoint connectors, quick chat, chart answers, analytics dashboard, the second starter pack, the M3 hybrid demo. Do not cut the isolation test, the gateway rule, the guard checkpoints or the audit log.

## 8. What this plan does not give you

- **Not production-ready.** No load testing, security testing, disaster recovery or operational readiness. Do not put customer data on it.
- **Not the MBD's architecture at scale.** Two applications and one PostgreSQL will not carry the MBD's design load. The module boundaries make the later split mechanical, but it is still work.
- **Not legacy parity.** No legacy tenant is migrated, and parity with the legacy system is not tested.
- **A realistic path to production** after week 13 is the MBD's own plan, entered at roughly its week 10 with the walking skeleton, contracts and most module logic already in place.

## 9. Decisions needed in week 1

| Decision | Recommended default |
|---|---|
| Start date | Monday 2026-11-16 |
| Model provider accounts and keys | Anthropic and OpenAI in W1; Gemini by W3; local Llama through an OpenAI-compatible server |
| Monthly model spend cap for the build | Set one before W3; the MBD suggests USD 15,000 for a full team, far more than a solo build needs |
| Microsoft 365 developer tenant for Teams | Request in W1 |
| ITSM system for the agentic demo | A ServiceNow developer instance or Jira Service Management free tier |
| Second machine for the hybrid and offline demos | Any machine able to run the Compose stack; a GPU helps for local Llama |
| Demo corpus and domains for the two starter packs | Pick two of the MBD's four starter packs (§7.10) by W5 |
