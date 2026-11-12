# 0006. Language policy and how latency is managed
Status: accepted · Date: 2026-11-13

## Context
Speed matters for the product. The question was whether Python should stay in the AI plane and whether modules can move to other languages.

## Decision
- Keep TypeScript for the control plane and Python for the AI plane. In a chat turn, model time and database time dominate; Python's own cost is a few milliseconds.
- Manage latency by design: streaming, parallel stages, connection reuse, caching, indexes, a fast model class for small tasks, per-stage tracing (see ARCHITECTURE.md, "Latency").
- Rewrite a component in another language only when a trace shows its own code is the bottleneck. The first candidates would be the gateway's streaming path and retrieval fusion.
- Keep every module replaceable: contracts are the only coupling, cross-module calls use an interface, contract tests run against the contract.

## Consequences
No premature rewrite and no second language to maintain today. Ingestion, guardrails, agent runtime and evaluation depend on Python libraries, so they are the costliest to port. The latency allocation in ARCHITECTURE.md is a proposal until measured.

## Alternatives considered
- Go or Rust for the AI plane: faster in-process, but loses the Python AI ecosystem for little end-to-end gain.
- Python everywhere: fewer languages, but the MBD already specifies TypeScript for the control plane.
