# Spec slice: identity
**App:** `apps/control` · **MBD service:** `eurus-identity-service` · **Source:** MBD §6.2, §16.3, §16.4 · **Built in:** step 2 (token validation only); step 12 (sign-in provider)

In step 2 the module folder is still a skeleton. **Token validation** (a bearer token becomes a `TenantContext`) lives in the shared chassis of each app (`apps/control/src/chassis/auth.ts`, later `apps/ai/eurus_ai/chassis/auth.py`) so every module can use it. Users, groups, invitations, API keys and the Eurus STS are deferred.

## Token validation (MBD §16.4.2, simplified)
| Check | Rule in the pilot |
|---|---|
| Signature | Verified against a JWKS URL (`EURUS_PLATFORM_OIDC_JWKS_URL`, used by Clerk or Keycloak later) or, for local work, a static public key (`EURUS_PLATFORM_JWT_PUBLIC_KEY_FILE`). Algorithms ES256 and RS256 only; `none` and HS* are rejected. |
| Issuer | Must equal `EURUS_PLATFORM_OIDC_ISSUER` |
| Audience | Must contain `eurus-api`. **Every token kind has its own audience** (this API: `eurus-api`; internal service tokens, widget tokens and tokens for other Eurus services each get a different one), so a token made for one service is never accepted by another (NEW-A; a side service's token being accepted by the main API is the failure this prevents). `typ: at+jwt` and a kind claim are enforced from step 12 (D-2c). |
| Time | `exp` and `iat` required; clock skew 60 s. A token older than `EURUS_PLATFORM_MAX_TOKEN_AGE_SECONDS` (default 3600; 900 in production from step 12) by its `iat` is refused even before `exp`; an `iat` more than 60 s in the future is refused (D-2g). |
| Required claims | `sub`, `eurus.tid`, `eurus.roles` (array). `eurus.oid` is required unless the tenant is `_platform`. |
| Tenant | `eurus.tid` must be a valid org key, exist, be `active`, and match `eurus.oid` (checked in the database, cached for a short time) |
| Header | Token only in `Authorization: Bearer` |
| Errors | Token at fault (missing, forged, expired, too old, wrong issuer or audience, bad claims, unknown signing key): 401 `EUR-API-0401` with the same text for every case; the precise reason is logged with the request id, never the token (D-2b). We cannot check it (key list or database unreachable, or any unexpected error): 503 `EUR-API-0503` with `Retry-After` (D-2a). Valid token but the action is not allowed: 403 `EUR-API-0403`. |

The MBD's `typ`, `jti`, `sid` revocation and `eurus.ver` checks are deferred with the STS.

## Fail-closed rule (D-2l)
When a check cannot run, the request is refused, never let through:
- **Signing keys.** The last good key list is refreshed every 10 minutes and kept for up to **1 hour** while the provider is unreachable (D-2i). After a failed fetch there is a 10-second back-off. A token with an unknown key id triggers one early refresh (at most once per 30 seconds). With no usable keys, the answer is 503.
- **Organisation status.** Checked in the database. An "active" answer is cached for **10 seconds per process**, so disabling an organisation takes effect within 10 s on every replica (D-2d). When disable/enable is built, an outbox event will clear the caches at once. A database failure gives 503.
- Unknown errors give 503, never 401 and never "allowed".

## Permissions (D-2k, D-2f)
Each protected route names one action with `@Permission(...)`. `chassis/permissions.ts` maps the action to a scope and to role groups:
- **Scope.** `platform` actions need a `_platform` token; `tenant` actions need a tenant token.
- **Default.** A route with neither `@Public` nor `@Permission` is refused, and a test checks that none exists.
- **PlatformAdmin.** It is valid only on a `_platform` token. A tenant token carrying it is refused with 401 (D-2h).

## Claims used
`sub` user id · `eurus.tid` orgKey (`_platform` for a PlatformAdmin-only token) · `eurus.oid` orgId · `eurus.roles` string[] · `eurus.ctx` channel (defaults to `api`).

## Roles
PlatformAdmin, OrgAdmin, Admin, DatasetAdmin, User, ExternalUser, Builder, LiveAgent, Auditor (MBD ADR-014). Unknown role names in a token are ignored.

## The tenant comes only from the token
A `_platform` token has no tenant and may call only platform actions. Anything that looks like an org key in a header or body is ignored; an undeclared query parameter is refused with 400.

## Local development tokens
`tools/dev-token.mjs` creates an ES256 key pair on first use (in `.dev-keys/`, git-ignored) and prints signed tokens. It stands in for the sign-in provider until step 12. The validation code is the same path production will use.

## Pilot note: Clerk
Step 12 replaces the dev tokens with Clerk. Validation stays generic JWT and JWKS, with no Clerk SDK in the control plane, so the provider can be swapped (Clerk, Keycloak, Entra) by configuration only. Clerk needs a JWT template that adds `eurus.tid`, `eurus.oid` and `eurus.roles`.

## Out of scope (deferred)
Users, groups, invitations, role assignments, service accounts and API keys, widget keys, token exchange, the Eurus STS and its signing keys, refresh tokens, revocation by `sid`.

## Acceptance checks
A valid token is accepted. Each of these returns 401 `EUR-API-0401` with the same text: expired, issued too long ago, issued in the future, wrong issuer, wrong audience (including another Eurus service's audience), tampered signature, missing `eurus.tid`, tenant not active, `eurus.oid` that does not match, a tenant token carrying PlatformAdmin. A key list that cannot be fetched, or a database that cannot confirm the tenant, returns 503 with `Retry-After`. While the provider is down, tokens keep working on the last good keys for up to 1 hour. A role or scope mismatch returns 403. A body or header carrying an org key is ignored; a query carrying one is refused.
