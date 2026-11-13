# Spec slice: identity
**App:** `apps/control` · **MBD service:** `eurus-identity-service` · **Source:** MBD §6.2, §16.3–§16.4 · **First built:** W1

In slice 1 the module folder is still a skeleton. **Token validation** (a bearer token becomes a `TenantContext`) is implemented in the shared chassis of both apps (`apps/control/src/chassis/auth.ts`, `apps/ai/eurus_ai/chassis/auth.py`) so every module can use it; it moves here when users and the Eurus STS arrive. Users, groups, invitations and API keys are deferred.

## Token validation (MBD §16.4)
- Signature verified against a JWKS URL (`EURUS_PLATFORM_OIDC_JWKS_URL`, used with Keycloak later) or, for local development, a static public key (`EURUS_PLATFORM_JWT_PUBLIC_KEY_FILE`, ES256).
- `iss` must equal `EURUS_PLATFORM_OIDC_ISSUER`; `aud` must contain `eurus-api`; clock skew 60 s.
- Claims: `sub`; `eurus.tid` = orgKey (`_platform` for PlatformAdmin-only tokens); `eurus.oid` = orgId; `eurus.roles` = string[]; `eurus.ctx`.
- The tenant comes **only** from `eurus.tid`. A `_platform` token has no tenant and may call only PlatformAdmin routes.
- Roles: PlatformAdmin, OrgAdmin, Admin, DatasetAdmin, User, ExternalUser, Builder, LiveAgent, Auditor.

## Local development tokens
`tools/dev-token.mjs` creates a key pair on first use (in `.dev-keys/`, git-ignored) and prints signed tokens. It stands in for Keycloak until sign-in is built; the validation code is the real production path.

## Acceptance checks
Valid token accepted; expired, wrong issuer, wrong audience, bad signature, missing `eurus.tid` each return 401 `EUR-API-0401`; a body, query or header carrying an org key is ignored.
