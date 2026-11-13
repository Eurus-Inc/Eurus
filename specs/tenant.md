# Spec slice: tenant
**App:** `apps/control` · **MBD service:** `eurus-tenant-service` · **Source:** MBD §6.1, §21.13 · **First built:** W1 (slice 1 of the core product)

Organizations and their provisioning. In slice 1 only: create an organization, read the current one.

## API prefixes owned
- `/api/v1/orgs`

## In scope (slice 1)
| Method | Path | Role | Result |
|---|---|---|---|
| POST | `/api/v1/orgs` | PlatformAdmin | `{name, orgKey?}` → 201 `Organization`. MBD returns 202 plus a provisioning saga; slice 1 provisions synchronously. (MBD §21.13) |
| GET | `/api/v1/orgs/current` | any authenticated | `Organization` of the token's tenant |

`Organization`: `{orgId, orgKey, name, status: "active", createdAt}`. `orgKey` is derived from the name when omitted and must match `^[a-z0-9]{3,32}$`; a duplicate returns 409 `EUR-ORG-0409` (MBD ORG-0003 is the validation code, 409 is the generic conflict).

## Provisioning (synchronous)
In one transaction: insert into `platform.orgs`, create schema `t_<orgKey>`, run every control module's tenant migrations. The AI plane creates its own tenant tables lazily (see ingestion).

## Data owned
`platform.orgs(org_id uuid pk, org_key text unique, name text, status text, created_at timestamptz)`.

## Out of scope (deferred)
Provisioning saga with retry, key-availability, branding, settings versions, plans and quotas, BYOK credentials, disable/restore/delete, `orgs/resolve`.

## Acceptance checks
- A PlatformAdmin token can create an org; the schema `t_<orgKey>` exists afterwards.
- A non-admin token gets 403; no token gets 401; both as problem+json.
- A duplicate key gets 409.
- `GET /orgs/current` returns the token's tenant only.
