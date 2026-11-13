# Spec slices

The Master Build Document (MBD) is too large for a person or an agent to hold at once. Each file here is the slice of the MBD that one module is built from, cut down to what the build plan needs. The MBD remains the source of truth; it is kept outside this repository.

| Module | App | MBD service | Source | Steps |
|---|---|---|---|---|
| [`tenant`](tenant.md) | control | `eurus-tenant-service` | MBD §6.1 | 1, 2 |
| [`identity`](identity.md) | control | `eurus-identity-service` | MBD §6.2, §16 | 2, 12 |
| [`dataset`](dataset.md) | control | `eurus-dataset-service` | MBD §6.3 | 3 |
| [`assistant`](assistant.md) | control | `eurus-assistant-service` | MBD §6.4, §13, §17.2 | 13 |
| [`conversation`](conversation.md) | control | `eurus-conversation-service` | MBD §6.5, §17.4 | 4 |
| [`governance`](governance.md) | control | `eurus-governance-service` | MBD §6.9, §15 | 20 |
| [`notification`](notification.md) | control | `eurus-notification-service` | MBD §6.8 | 21 |
| [`analytics`](analytics.md) | control | `eurus-analytics-service` | MBD §6.7 | 22 |
| [`liveagent`](liveagent.md) | control | `eurus-liveagent-service` | MBD §6.6, §17.11 | 23 |
| [`workflow`](workflow.md) | control | `eurus-workflow-service` | MBD §6.10, §18.4 | 26 |
| [`gateway`](gateway.md) | ai | `eurus-model-gateway` | MBD §6.15, §12 | 6, 11 |
| [`ingestion`](ingestion.md) | ai | `eurus-ingestion-service` | MBD §6.11, §9 | 7 |
| [`retrieval`](retrieval.md) | ai | `eurus-retrieval-service` | MBD §6.13, §10 | 8 |
| [`orchestrator`](orchestrator.md) | ai | `eurus-orchestrator-service` | MBD §6.14, §17.5 | 9, 14 |
| [`guardrails`](guardrails.md) | ai | `eurus-guardrails-service` | MBD §6.16, §15.2 | 15 |
| [`evaluation`](evaluation.md) | ai | `eurus-evaluation-service` | MBD §6.19, §14 | 16 |
| [`knowledge`](knowledge.md) | ai | `eurus-knowledge-service` | MBD §6.12, §7, §8 | 18, 19 |
| [`agentruntime`](agentruntime.md) | ai | `eurus-agent-runtime` | MBD §6.17, §18.5 | 27 |
| [`connectorhub`](connectorhub.md) | ai | `eurus-connector-hub` | MBD §6.18, §19 | 28 |
