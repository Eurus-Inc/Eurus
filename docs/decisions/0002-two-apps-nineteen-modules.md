# 0002. Two applications with nineteen modules, not nineteen services
Status: accepted · Date: 2026-11-13 · Departs from MBD §5–§6

## Context
The MBD specifies 19 services and 3 front-ends. A solo builder cannot operate that many deployables in 13 weeks.

## Decision
The 19 services become 19 modules inside two applications: `eurus-control` (TypeScript, 10 modules) and `eurus-ai` (Python, 9 modules, `api` and `worker` roles). Module names, API prefixes and table ownership are exactly the MBD's. A lint check allows imports only through a module's public entry point.

## Consequences
Far less to deploy and debug. The cost is that the boundaries are enforced by tooling, not by the network, so discipline matters; the rules in ARCHITECTURE.md keep a later split mechanical. Independent scaling per module is not available until a module is split out.

## Alternatives considered
- 19 deployables: matches the MBD but too much operational work for one person.
- One application per language with no module rules: fastest, but makes the later split expensive.
