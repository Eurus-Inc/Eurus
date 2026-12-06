# Spec slice: identity
**App:** `apps/control` · **MBD service:** `eurus-identity-service` · **Source:** MBD §6.2, §16.3, §16.4 · **Built in:** step 2 (token validation only); step 12 (sign-in provider)

In step 2 the module folder is still a skeleton. **Token validation** (a bearer token becomes a `TenantContext`) lives in the shared chassis of each app (`apps/control/src/chassis/auth.ts`, later `apps/ai/eurus_ai/chassis/auth.py`) so every module can use it. Users, groups, invitations, API keys and the Eurus STS are deferred.

## Token validation (MBD §16.4.2, simplified)
| Check | Rule in the pilot |
|---|---|
| Signature | Verified against a JWKS URL (`EURUS_PLATFORM_OIDC_JWKS_URL`, used by Clerk or Keycloak later) or, for local work, a static public key (`EURUS_PLATFORM_JWT_PUBLIC_KEY_FILE`). Algorithms ES256 and RS256 only; `none` and HS* are rejected. |
| Issuer | Must equal `EURUS_PLATFORM_OIDC_ISSUER` |
| Audience | Must contain `eurus-api` |
| Time | `exp` and `iat` required; clock skew 60 s |
| Required claims | `sub`, `eurus.tid`, `eurus.roles` (array). `eurus.oid` is required unless the tenant is `_platform`. |
| Tenant | `eurus.tid` must be a valid org key, exist, be `active`, and match `eurus.oid` (checked in the database, cached for a short time) |
| Header | Token only in `Authorization: Bearer` |
| Errors | Missing or invalid token: 401 `EUR-API-0401`. Valid token but role not allowed: 403 `EUR-API-0403`. |

The MBD's `typ`, `jti`, `sid` revocation and `eurus.ver` checks are deferred with the STS.

## Claims used
`sub` user id · `eurus.tid` orgKey (`_platform` for a PlatformAdmin-only token) · `eurus.oid` orgId · `eurus.roles` string[] · `eurus.ctx` channel (defaults to `api`).

## Roles
PlatformAdmin, OrgAdmin, Admin, DatasetAdmin, User, ExternalUser, Builder, LiveAgent, Auditor (MBD ADR-014). Unknown role names in a token are ignored.

## The tenant comes only from the token
A `_platform` token has no tenant and may call only PlatformAdmin routes. Anything that looks like an org key in a header, query or body is ignored.

## Local development tokens
`tools/dev-token.mjs` creates an ES256 key pair on first use (in `.dev-keys/`, git-ignored) and prints signed tokens. It stands in for the sign-in provider until step 12. The validation code is the same path production will use.

## Pilot note: Clerk
Step 12 replaces the dev tokens with Clerk. Validation stays generic JWT and JWKS, with no Clerk SDK in the control plane, so the provider can be swapped (Clerk, Keycloak, Entra) by configuration only. Clerk needs a JWT template that adds `eurus.tid`, `eurus.oid` and `eurus.roles`.

## Out of scope (deferred)
Users, groups, invitations, role assignments, service accounts and API keys, widget keys, token exchange, the Eurus STS and its signing keys, refresh tokens, revocation by `sid`.

## Acceptance checks
A valid token is accepted. Each of these returns 401 `EUR-API-0401`: expired, wrong issuer, wrong audience, tampered signature, missing `eurus.tid`, tenant not active, `eurus.oid` that does not match. A role mismatch returns 403. A body, query or header carrying an org key is ignored.
