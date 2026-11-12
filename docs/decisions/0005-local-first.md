# 0005. Build and test locally first, in a lean container stack
Status: accepted · Date: 2026-11-13

## Context
No servers exist yet. The development machine is an Apple M1 with 8 GB of RAM and limited free disk.

## Decision
Develop and test locally. Containers run in Colima (2 CPUs, 3 GB). The local Compose stack starts PostgreSQL with pgvector and Redis by default; MinIO, Keycloak, Neo4j and the apps are optional groups started only when a week of the plan needs them. No servers are created until the walking skeleton works. A project-local Docker configuration folder is used, so the user's global Docker settings are not changed.

## Consequences
No hosting cost for now. Disk and memory are the tightest limits; heavy images (Neo4j, Keycloak, local models) are pulled only when needed. If the machine becomes too small, a cloud development environment is the fallback.

## Alternatives considered
- Docker Desktop: heavier on 8 GB of RAM.
- A server per environment from day one: cost with nothing to deploy yet.
