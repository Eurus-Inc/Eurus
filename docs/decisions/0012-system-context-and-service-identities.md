# 0012. System context and service identities (design now, code at step 7)
Status: accepted · Date: 2026-12-22

## Context
Workers (ingestion, step 7) and platform jobs (governance, step 20; deployment modes, step 29) must act without a signed-in user. Some of them work across tenants. If this is improvised later, the usual result is a "god" identity that can read everything. Two of the reference platforms show this:
- **Chatwoot** admits any agent bot to its whole account.
- **LibreChat** has a service token that its main API also accepts.

This answers D-2e and adds the least-privilege rule from the deep-dive comparison (NEW-D).

## Decision
1. **Two separate types.**
   - `TenantContext` (one tenant, from a validated token) is unchanged.
   - A new `SystemContext` names a job and its purpose. It can never be built from an HTTP request; only worker and job entry points create it.
2. **Per-tenant work runs as a tenant.** A job that touches tenant data receives the org key in its job message (written by our own code from a validated context, like the outbox). It builds a `TenantContext` for that one tenant. It then reaches data only through `Db.withTenant`, exactly like a request.
3. **Cross-tenant work is explicit and narrow.** Only named platform jobs (migrations, retention, offboarding) use `SystemContext`. Each one lists the platform tables it may touch, and runs under its own `Db` method. Every run is logged with the job name.
4. **Service and bot identities get least privilege (NEW-D).**
   - A service token names a kind (`eurus.kind`), a tenant and the actions it may perform.
   - It is issued for one audience (not `eurus-api`).
   - It is checked through the same permission table as users.
   - It is never "everything in the tenant".
5. **No shared "internal" secret** that grants access to any tenant by putting a tenant id in the body. Dify's inner API does that; we will not.

## Consequences
- Step 7 has a fixed shape for workers.
- Platform jobs need a small amount of extra code (an explicit list of allowed tables and actions).
- Reviewing a cross-tenant action means finding the few `SystemContext` entry points, which is easy.

## Alternatives considered
- A superuser tenant id (for example `_system`) on a normal token: easy to misuse and easy to leak into requests.
- An internal API key with the tenant in the body (Dify's inner API): one leaked key reaches every tenant.
- Bot identities admitted to a whole tenant (Chatwoot): more privilege than any bot needs.
