# 0003. PostgreSQL and an outbox table instead of MongoDB and a message broker
Status: accepted · Date: 2026-11-13 · Departs from MBD ADR-004, ADR-009

## Context
The MBD uses a MongoDB-compatible store and Azure Service Bus or RabbitMQ. Each is another system to run and to fit on a small machine.

## Decision
For the 90-day build, operational data lives in PostgreSQL JSONB tables inside the per-tenant schema `t_<orgKey>`, and events go through an outbox table in PostgreSQL that the worker polls. The CloudEvents envelope, event names and payloads follow the MBD. Neo4j Community is used for the graph, with a mandatory tenant id on every node.

## Consequences
Two fewer systems. Data access goes through repositories, so a MongoDB implementation and a real broker can be added behind the same interfaces later. Polling adds some delay to events and is not meant for high volume.

## Alternatives considered
- MongoDB and RabbitMQ now: closer to the MBD, but memory and operations cost with no demo benefit.
