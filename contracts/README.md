# Contracts

The wire contracts of Eurus. A module's contract is written here **before** the module is built,
taken from the MBD (§21 endpoints and events, Appendix B schemas). Code and tests follow the contract.

| Path | Content |
|---|---|
| `openapi/control.yaml` | Public API of `apps/control` |
| `openapi/ai.yaml` | Public and internal API of `apps/ai` |
| `schemas/` | JSON Schema 2020-12 for shared types |
| `events/` | CloudEvents envelope and one schema per event `data` |
| `errors.json` | Catalogue of error codes (`EUR-<AREA>-nnnn`) |
| `conformance/` | Shared test cases both apps must pass: tokens, request ids, error bodies, the outbox protocol, and example chat turns (`chat-turn.json`, protocol 1) for the AI plane and the web app |

Conventions (Build Guide §1.5): paths `/api/v1/<collection>/{id}`, cursor pagination, RFC 9457 errors,
event types `eurus.<domain>.<entity>.<verb>.v<n>`, UUIDv7 entity IDs.
