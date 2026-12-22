# Spec slice: tenant
**App:** `apps/control` · **MBD service:** `eurus-tenant-service` · **Source:** MBD §6.1, §21.13 · **Built in:** step 2 (the rest of the module later)

Organizations and their provisioning. Step 2 covers only: create an organization (with its tenant schema), and read the caller's own organization.

## API prefixes owned
- `/api/v1/orgs`

## In scope (step 2)
| Method | Path | Role | Result |
|---|---|---|---|
| POST | `/api/v1/orgs` | PlatformAdmin, on a `_platform` token only (action `org.create`) | `{name, orgKey?}` -> 201 `Organization`. The MBD returns 202 plus a provisioning saga; the pilot provisions synchronously in one transaction. |
| GET | `/api/v1/orgs/current` | any tenant member (action `org.read`) | The `Organization` of the token's tenant, and only that one |

`Organization`: `{orgId, orgKey, name, status: "active", createdAt}`.
- `orgKey` is derived from the name when omitted (lower case letters and digits only, at most 32) and must match `^[a-z0-9]{3,32}$`.
- `orgId` is a UUIDv7 and never changes.
- A key that is already used returns 409 `EUR-ORG-0409`. A name that cannot produce a valid key returns 400 with a pointer to the field.
- Reserved words cannot be keys (`platform`, `public`, `admin`, `system`, `root`, `api`, `internal`, `eurus`, `default`, `test`, ...; list in `tenant.service.ts`, decision D-2m): 400 with code `reserved` and a pointer to `/orgKey` or `/name`.

## Provisioning (synchronous)
In one transaction:
1. insert the row in `platform.orgs`
2. create the schema `t_<orgKey>`
3. run the tenant migrations of every control module that owns tenant tables

If any step fails, nothing is kept (no org row and no schema). The AI plane creates its own tenant tables lazily when it first sees the tenant.

## Data owned
`platform.orgs(org_id uuid pk, org_key text unique, name text, status text, created_at timestamptz)`

## Rules this step must keep
- The tenant is read **only** from the validated token (see `identity.md`). No header, query or body value can choose a tenant.
- Repositories take a `TenantContext`, never a raw org key string.
- The token's tenant must exist and be `active`, and `eurus.oid` must match the stored `org_id`; otherwise 401. If the database cannot be asked, 503 (fail closed, `identity.md`).

## Out of scope (deferred)
Provisioning saga with retry and operations endpoint, key-availability check, branding, settings versions, plans and quotas, BYOK credentials, disable / enable / offboard, `orgs/resolve`, events (`eurus.tenant.organization.*`).

## Acceptance checks
- A PlatformAdmin token can create an org, and the schema `t_<orgKey>` exists afterwards.
- A tenant token that carries PlatformAdmin is refused (401) and cannot create an org.
- A reserved key, given or derived, gets 400.
- A failed provisioning leaves no org row and no schema.
- A non-admin token gets 403, no token gets 401, both as `application/problem+json`.
- A duplicate key gets 409.
- `GET /api/v1/orgs/current` returns the token's own tenant, never another one.
- A token for a tenant that does not exist, or is not active, is refused with 401.
