# Spec slices

The Master Build Document (MBD) is too large for a person or an agent to hold at once. Each file here is the slice of the MBD that one module is built from, cut down to what the 90-day build needs. The MBD remains the source of truth; it is kept outside this repository.

| Module | App | MBD service | Source | First built |
|---|---|---|---|---|
| [`tenant`](tenant.md) | control | `eurus-tenant-service` | MBD §6.1 | W1 |
| [`identity`](identity.md) | control | `eurus-identity-service` | MBD §6.2, §16 | W1 |
| [`dataset`](dataset.md) | control | `eurus-dataset-service` | MBD §6.3 | W2 |
| [`assistant`](assistant.md) | control | `eurus-assistant-service` | MBD §6.4, §13, §17.2 | W4 |
| [`conversation`](conversation.md) | control | `eurus-conversation-service` | MBD §6.5, §17.4 | W2 |
| [`governance`](governance.md) | control | `eurus-governance-service` | MBD §6.9, §15 | W2 (audit), W5 |
| [`notification`](notification.md) | control | `eurus-notification-service` | MBD §6.8 | W8 |
| [`analytics`](analytics.md) | control | `eurus-analytics-service` | MBD §6.7 | W8 |
| [`liveagent`](liveagent.md) | control | `eurus-liveagent-service` | MBD §6.6, §17.11 | W8 |
| [`workflow`](workflow.md) | control | `eurus-workflow-service` | MBD §6.10, §18.4 | W9 |
| [`gateway`](gateway.md) | ai | `eurus-model-gateway` | MBD §6.15, §12 | W2, W3 |
| [`ingestion`](ingestion.md) | ai | `eurus-ingestion-service` | MBD §6.11, §9 | W2, W3 |
| [`retrieval`](retrieval.md) | ai | `eurus-retrieval-service` | MBD §6.13, §10 | W2, W3 |
| [`orchestrator`](orchestrator.md) | ai | `eurus-orchestrator-service` | MBD §6.14, §17.5 | W2, W4 |
| [`guardrails`](guardrails.md) | ai | `eurus-guardrails-service` | MBD §6.16, §15.2 | W5 |
| [`evaluation`](evaluation.md) | ai | `eurus-evaluation-service` | MBD §6.19, §14 | W5 |
| [`knowledge`](knowledge.md) | ai | `eurus-knowledge-service` | MBD §6.12, §7, §8 | W6, W7 |
| [`agentruntime`](agentruntime.md) | ai | `eurus-agent-runtime` | MBD §6.17, §18.5 | W9 |
| [`connectorhub`](connectorhub.md) | ai | `eurus-connector-hub` | MBD §6.18, §19 | W9, W11 |
