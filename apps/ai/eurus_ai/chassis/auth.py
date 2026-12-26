"""Who is calling, and which organisation ("tenant") they belong to (the twin of the control plane's auth.ts).

Every route is either public (health checks) or names an action: ``Depends(require("ai.context.read"))``. ``require``
reads the bearer token, checks it, checks the organisation, checks the action, and returns an AuthContext. From then on
the tenant comes ONLY from that checked token (``eurus.tid``); no header, query or body can choose it (R1).

Answers, in the same order and with the same codes as the control plane (contracts/conformance/tokens.json):
  - 401 when the TOKEN is at fault (forged, expired, too old, wrong issuer or audience, bad claims, unknown key, or
    an organisation that does not exist). The client always gets the same short text; the reason goes to the log only.
  - 503 with Retry-After when WE cannot check it (the key list or the database is unreachable, or this tenant's
    tables failed to migrate). Anything unexpected also counts as 503: an unknown error is never "your token is bad".
  - 403 EUR-ORG-0403 when the token is good but its organisation is disabled (D-5p).
  - 403 EUR-API-0403 when the caller may not perform the route's action.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import jwt
from fastapi import FastAPI, Request
from fastapi.routing import APIRoute

from eurus_ai.chassis.db import Database
from eurus_ai.chassis.errors import Problem, forbidden, org_disabled, unauthenticated, unavailable
from eurus_ai.chassis.ids import is_uuid
from eurus_ai.chassis.keys import KeysUnavailableError, NoMatchingKeyError
from eurus_ai.chassis.logging import set_request_context
from eurus_ai.chassis.permissions import can
from eurus_ai.chassis.settings import Settings
from eurus_ai.chassis.tenant import ROLES, TenantContext, is_valid_org_key

log = logging.getLogger("eurus_ai.auth")

# The client text for every token fault. Saying which check failed would help an attacker tune a forgery.
TOKEN_NOT_VALID = "Token is not valid"
# Allowed clock difference between this server and the sign-in provider.
CLOCK_TOLERANCE_S = 60
ALGORITHMS = ("ES256", "RS256")
# How long "this organisation is active" is remembered, so most requests skip the database (D-2d). Bounded in size.
ORG_CACHE_S = 10
ORG_CACHE_MAX = 10_000


class KeySource(Protocol):
    async def get_key(self, kid: str | None, alg: str) -> Any: ...
    def age_seconds(self) -> int | None: ...


class TenantGate(Protocol):
    """What auth needs from the migration runner: "may this tenant be served now?" (first-use migration, D-5f)."""

    async def ensure_ready(self, org_key: str) -> bool: ...


@dataclass(frozen=True, slots=True)
class AuthContext:
    user_id: str
    roles: tuple[str, ...]
    # None for a platform-only token (`eurus.tid` = "_platform"), which belongs to no organisation.
    tenant: TenantContext | None
    # Where the call came from (api, web, widget...). Defaults to "api".
    channel: str


class Authenticator:
    def __init__(self, settings: Settings, db: Database, keys: KeySource | None, gate: TenantGate) -> None:
        self._settings = settings
        self._db = db
        self._keys = keys
        self._gate = gate
        # orgKey:orgId -> monotonic time until which "active" is trusted. Only successes are remembered.
        self._org_cache: dict[str, float] = {}

    @property
    def keys(self) -> KeySource | None:
        return self._keys

    async def authenticate(self, authorization: str | None) -> AuthContext:
        # The token is accepted only in the Authorization header, never in a query string (those end up in logs).
        if not authorization or not authorization.startswith("Bearer "):
            raise unauthenticated()
        # A server with no key cannot tell good tokens from bad ones. That is our fault, not the caller's: 503.
        if self._keys is None:
            raise unavailable("No token verification key is configured", 30)
        claims = await self._verify(authorization[7:])
        return await self._to_auth(claims)

    def _refuse(self, reason: str) -> Problem:
        # At info, not warn: a refused token is the caller's problem, not ours (MBD §5.9.10, D-5n). Never the token.
        log.info("token refused: %s", reason)
        return unauthenticated(TOKEN_NOT_VALID)

    async def _verify(self, token: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError:
            raise self._refuse("malformed") from None
        alg = header.get("alg")
        # Only these two signature types. This also rules out "none" (no signature) and shared-secret HS* tokens, which
        # an attacker could forge by using our public key as the secret.
        if alg not in ALGORITHMS:
            raise self._refuse("algorithm_not_allowed")
        try:
            key = await self._keys.get_key(header.get("kid"), alg)  # type: ignore[union-attr]
        except KeysUnavailableError as err:
            log.error("%s", err)
            raise unavailable("Cannot verify tokens right now; try again shortly", 10) from None
        except NoMatchingKeyError:
            raise self._refuse("unknown_signing_key") from None
        except Exception as err:  # noqa: BLE001 - never blame the caller for our surprise
            log.error("token check failed unexpectedly: %s: %s", type(err).__name__, err)
            raise unavailable("Cannot verify tokens right now; try again shortly", 10) from None
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=[alg],
                audience=self._settings.audience,
                issuer=self._settings.oidc_issuer,
                leeway=CLOCK_TOLERANCE_S,
                # `jti` is not ours to check (the control plane does not either): only the claims below decide.
                options={"require": ["exp", "iat", "sub"], "verify_jti": False},
            )
        except jwt.ExpiredSignatureError:
            raise self._refuse("expired") from None
        except jwt.ImmatureSignatureError:
            raise self._refuse("issued_in_future") from None
        except jwt.InvalidSignatureError:
            raise self._refuse("bad_signature") from None
        except (
            jwt.MissingRequiredClaimError,
            jwt.InvalidAudienceError,
            jwt.InvalidIssuerError,
            jwt.InvalidIssuedAtError,
            jwt.exceptions.InvalidSubjectError,
        ):
            raise self._refuse("claim_check_failed") from None
        except jwt.InvalidAlgorithmError:
            raise self._refuse("algorithm_not_allowed") from None
        except jwt.InvalidTokenError:
            raise self._refuse("malformed") from None
        except Exception as err:  # noqa: BLE001
            log.error("token check failed unexpectedly: %s: %s", type(err).__name__, err)
            raise unavailable("Cannot verify tokens right now; try again shortly", 10) from None
        # PyJWT turns a numeric STRING time into a number; the control plane (jose) refuses one. Refuse it here too,
        # so the two apps give the same answer to the same token (contracts/conformance/tokens.json).
        for name in ("exp", "iat", "nbf"):
            value = claims.get(name)
            if name in claims and (isinstance(value, bool) or not isinstance(value, int | float)):
                raise self._refuse("claim_check_failed")
        # A token older than this is refused even if `exp` is later (D-2g): it bounds how long a stolen token works.
        if time.time() - float(claims["iat"]) - CLOCK_TOLERANCE_S > self._settings.max_token_age_seconds:
            raise self._refuse("too_old")
        return claims

    async def _to_auth(self, p: dict[str, Any]) -> AuthContext:
        sub, tid, oid, raw_roles = p.get("sub"), p.get("eurus.tid"), p.get("eurus.oid"), p.get("eurus.roles")
        if not isinstance(sub, str) or not isinstance(tid, str) or not isinstance(raw_roles, list):
            raise self._refuse("missing_claims")
        # A role name we do not know is ignored rather than trusted.
        roles = tuple(r for r in raw_roles if isinstance(r, str) and r in ROLES)
        channel = p["eurus.ctx"] if isinstance(p.get("eurus.ctx"), str) else "api"

        if tid == "_platform":
            # A platform token has no organisation, so it is only meaningful for platform administrators.
            if "PlatformAdmin" not in roles:
                raise self._refuse("platform_token_without_platform_admin")
            return AuthContext(user_id=sub, roles=roles, tenant=None, channel=channel)
        # PlatformAdmin belongs ONLY on platform tokens (D-2h). On a tenant token the provider's role mapping is wrong.
        if "PlatformAdmin" in roles:
            raise self._refuse("platform_role_on_tenant_token")
        if not is_valid_org_key(tid) or not is_uuid(oid):
            raise self._refuse("bad_tenant_claims")
        await self._assert_active_org(tid, oid)
        # A tenant whose AI tables failed to migrate must not be served on a half-migrated schema (D-1l, D-5f).
        if not await self._gate.ensure_ready(tid):
            raise unavailable("This organization is temporarily unavailable", 60)
        tenant = TenantContext(org_key=tid, org_id=oid, user_id=sub, roles=roles)
        return AuthContext(user_id=sub, roles=roles, tenant=tenant, channel=channel)

    async def _assert_active_org(self, org_key: str, org_id: str) -> None:
        """The organisation must exist with this id (else 401) and be active (else 403 EUR-ORG-0403).

        The id check means a token cannot be reused for a different organisation that later gets the same key. If the
        database cannot be asked, the answer is 503, never "allowed" (fail closed, D-2l).
        """
        cache_key = f"{org_key}:{org_id}"
        if self._org_cache.get(cache_key, 0.0) > time.monotonic():
            return
        try:
            rows = await self._db.platform_query(
                "SELECT status FROM platform.orgs WHERE org_key = %s AND org_id = %s", (org_key, org_id)
            )
        except Exception as err:  # noqa: BLE001
            log.error("organization check failed: %s", type(err).__name__)
            raise unavailable("Cannot check the organization right now; try again shortly") from None
        if not rows:
            raise self._refuse("unknown_tenant")
        if rows[0]["status"] != "active":
            log.info("token refused: tenant_not_active")
            raise org_disabled()
        if len(self._org_cache) >= ORG_CACHE_MAX:
            self._org_cache.clear()
        self._org_cache[cache_key] = time.monotonic() + ORG_CACHE_S


# ----------------------------------------------------------------------------------------- FastAPI dependencies


def require(action: str) -> Callable:
    """A route dependency: the caller must hold a valid token AND be allowed to perform `action`."""

    async def dependency(request: Request) -> AuthContext:
        auth: Authenticator = request.app.state.chassis.auth
        ctx = await auth.authenticate(request.headers.get("authorization"))
        # For log lines only: who is calling and for which tenant. Never read back for access checks.
        set_request_context(tenant=ctx.tenant.org_key if ctx.tenant else "_platform", user_id=ctx.user_id)
        if not can(ctx.roles, ctx.tenant is None, action):
            raise forbidden("Your role does not allow this")
        request.state.auth = ctx
        return ctx

    dependency.eurus_action = action  # type: ignore[attr-defined]
    return dependency


def public() -> Callable:
    """A route dependency that marks a route as open to callers without a token (health checks only)."""

    async def dependency() -> None:
        return None

    dependency.eurus_public = True  # type: ignore[attr-defined]
    return dependency


def tenant_of(ctx: AuthContext) -> TenantContext:
    """The caller's tenant. A platform-only token has none, so it is refused with 403."""
    if ctx.tenant is None:
        raise forbidden("This route needs a tenant token")
    return ctx.tenant


def unguarded_routes(app: FastAPI) -> list[str]:
    """Routes that are neither public nor name an action. Start-up refuses to run with any (fail closed)."""

    def marks(call) -> bool:
        return bool(getattr(call, "eurus_action", None) or getattr(call, "eurus_public", False))

    def marked(dependant) -> bool:
        return any(marks(d.call) or marked(d) for d in dependant.dependencies)

    found: list[str] = []

    def walk(routes, inherited: list) -> None:
        for r in routes:
            if isinstance(r, APIRoute):
                if not (marked(r.dependant) or any(marks(d.dependency) for d in inherited)):
                    found.append(f"{','.join(sorted(r.methods or []))} {r.path}")
            elif hasattr(r, "original_router"):
                # FastAPI includes routers lazily; their own routes, and dependencies added at include time, are here.
                context = getattr(r, "include_context", None)
                walk(r.original_router.routes, inherited + list(getattr(context, "dependencies", []) or []))
            else:
                # A WebSocket route, a mounted sub-app or a plain Starlette route cannot carry our dependencies, so it
                # would run unchecked. None is allowed until the chassis knows how to guard it.
                found.append(f"{type(r).__name__} {getattr(r, 'path', '?')}")

    walk(app.routes, [])
    return found
