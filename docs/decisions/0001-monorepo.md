# 0001. One monorepo
Status: accepted · Date: 2026-11-13

## Context
The build is done by one person directing AI agents. The wire contracts, both back ends and the front end change together.

## Decision
All code lives in one repository, `Krsna7/Eurus`, with a folder per app and one folder per module. This matches the Build Guide's recommended layout.

## Consequences
A contract change and the code on both sides land in one pull request, and one test run proves a consistent version. A module can still be deployed separately later from the same repository. Separate repositories would only help if separate teams needed separate access or release schedules.

## Alternatives considered
- One repository per service: coordinated releases for every contract change, and agents lose cross-module context.
