# 0011. Token validation hardening after the reference-repo review
Status: accepted · Date: 2026-12-22

## Context
A review of step 2 (tenant and token validation) against seven open source platforms found two defects:
- **A tenant token could create organisations.** A tenant token whose roles included PlatformAdmin passed the only check on `POST /api/v1/orgs`.
- **An outage logged everyone out.** A sign-in provider outage turned every request into 401, and a database error in the organisation check became 500.

It also raised decisions D-2a to D-2o (`notes/steps/Review Step 2 vs Reference Repos.md`, `notes/steps/Step 2 Upgrades After Deep Dives.md`). On 2026-12-22 the owner accepted the lean answer for all of them and asked for the Must and Should items.

## Decision
The owner's answers:
- **D-2a** Token faults give 401. When we cannot check a token (key list or database unreachable, unknown error), the answer is 503 with Retry-After.
- **D-2b** The refusal reason is logged from a fixed list, with the request id and never the token. The client text is the same for every case.
- **D-2c** One audience per token kind now (written into `specs/identity.md`, with a test). `typ: at+jwt` and a kind claim come at step 12.
- **D-2d** Keep the 10 s per-process "org active" cache. An outbox invalidation event comes when disable/enable is built.
- **D-2e** The system context is designed now (decision 0012); the code comes at step 7.
- **D-2f, D-2k** One central permission table (`chassis/permissions.ts`) with named role groups. Every protected route names an action, and a route without one is refused.
- **D-2g** Maximum token age of 1 h by `iat` (config), and a future `iat` is refused. Production moves to 15 min at step 12.
- **D-2h** A tenant token carrying PlatformAdmin is refused (401) and logged.
- **D-2i** The last good key list is served for up to 1 h during a provider outage, with a 10 s back-off after a failed fetch and one early refresh on an unknown key id (30 s cool-down).
- **D-2j** A suspended organisation gets its own answer when disable/enable is built.
- **D-2l** The fail-closed rule is written in `specs/identity.md`.
- **D-2m** Human org keys stay, with a reserved-word list.
- **D-2n** Rate limits go at the edge for public paths, and in the identity module for login (step 12).
- **D-2o** Early revocation will use a `valid_after` per user and per tenant (step 12).

## Consequences
- **Outages degrade instead of logging users out.** A provider outage of up to an hour is invisible to users. Clients get 503 + Retry-After instead of being told to sign in again.
- **Removing a compromised signing key takes time.** Its keys stay trusted for up to an hour unless the process restarts.
- **Every new route must name a permission.** A forgotten one fails closed, and a test also catches it.
- **The platform role is fenced off.** A provider role-mapping mistake can no longer grant platform power to a tenant user.

## Alternatives considered
- jose's built-in remote key set alone: it forgets its keys on expiry, so an outage longer than 10 minutes logs everyone out.
- Dropping the PlatformAdmin role silently from tenant tokens: it hides a misconfigured provider.
- Role lists on each route: they repeat and drift, and they cannot express "platform token only".
