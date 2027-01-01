# Documentation

| Document | What it answers |
|---|---|
| [BUILD-PLAN.md](BUILD-PLAN.md) | What are we building, in which order (one service per step), and what is deferred? |
| [ARCHITECTURE.md](ARCHITECTURE.md) | How is the system shaped, what are the rules, and how do we keep it fast and portable? |
| [DEPLOYMENT.md](DEPLOYMENT.md) | How do the three environments, the pipelines and the review automation work? |
| [PROGRESS.md](PROGRESS.md) | What has been done, and when? |
| `decisions/` | Why did we choose what we chose? One short record per decision. |

The full specification is the Master Build Document (MBD), kept outside this repository.
Per-module extracts are in [`../specs`](../specs).

## Decision records

| # | Decision |
|---|---|
| [0001](decisions/0001-monorepo.md) | One monorepo |
| [0002](decisions/0002-two-apps-nineteen-modules.md) | Two applications with nineteen modules, not nineteen services |
| [0003](decisions/0003-postgres-and-outbox.md) | PostgreSQL and an outbox table instead of MongoDB and a message broker |
| [0004](decisions/0004-three-environments.md) | Three environments: dev, civic, prod; build once, promote |
| [0005](decisions/0005-local-first.md) | Build and test locally first, in a lean container stack |
| [0006](decisions/0006-language-and-latency-policy.md) | Language policy and how latency is managed |
| [0007](decisions/0007-solo-review-and-protection.md) | Branch protection and automatic review for a solo owner |
| [0009](decisions/0009-service-by-service-review-gate.md) | Build service by service, with a review gate after each |
| [0010](decisions/0010-control-chassis-hardening.md) | Control chassis hardening after the reference-repo review |
| [0011](decisions/0011-token-validation-hardening.md) | Token validation hardening after the reference-repo review |
| [0012](decisions/0012-system-context-and-service-identities.md) | System context and service identities (design now, code at step 7) |
| [0013](decisions/0013-dataset-and-outbox-hardening.md) | Dataset and outbox hardening after the reference-repo review |
| [0014](decisions/0014-conversation-store.md) | Conversation store: lock and retry records in PostgreSQL, delete windows, kept edits |
| [0015](decisions/0015-ai-chassis.md) | AI plane chassis: async Python, a lease for long event handlers, shared conformance tests |
| [0016](decisions/0016-model-gateway.md) | Model gateway: in-process API shaped like ELA v1, one final stream event, MBD error numbers |
| [0017](decisions/0017-ingestion.md) | Ingestion: one lease consumer, index versions behind a pointer, a killable parse child, codes from 1001 |
| [0018](decisions/0018-retrieval.md) | Retrieval: one statement per embedding space, cosine as the one score, floors per space, no reranker yet |
| [0020](decisions/0020-orchestrator-entry-points.md) | Orchestrator entry points: many surfaces, one front door, a policy chosen by code |
| [0021](decisions/0021-step-9-grounded-turn.md) | Step 9: the grounded turn, its contract and the answer lease (writer token, three save outcomes, protocol 1) |
