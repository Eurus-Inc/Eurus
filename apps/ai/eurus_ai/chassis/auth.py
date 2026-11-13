"""Token validation. The tenant comes only from the validated token claim eurus.tid, never from the request."""

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, Request

from .db import get_db
from .errors import Problem
from .settings import get_platform_settings
from .tenant import ROLES, TenantContext, is_valid_org_key

_org_cache: dict[str, float] = {}
_jwks_clients: dict[str, jwt.PyJWKClient] = {}


@dataclass(frozen=True)
class Auth:
    user_id: str
    roles: tuple[str, ...]
    tenant: TenantContext | None  # None for platform-only tokens
    bearer: str  # forwarded, as the caller, to the control plane's internal API


def _unauthenticated(detail: str = "Authentication required") -> Problem:
    return Problem(401, "EUR-API-0401", detail)


def _signing_key(token: str) -> object:
    cfg = get_platform_settings()
    pem = cfg.public_key_pem()
    if pem:
        return pem
    if cfg.oidc_jwks_url:
        client = _jwks_clients.setdefault(cfg.oidc_jwks_url, jwt.PyJWKClient(cfg.oidc_jwks_url))
        return client.get_signing_key_from_jwt(token).key
    raise Problem(503, "EUR-API-0503", "No token verification key is configured")


async def authenticate(request: Request) -> Auth:
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer "):
        raise _unauthenticated()
    token = header[7:]
    cfg = get_platform_settings()
    try:
        key = await asyncio.to_thread(_signing_key, token)
        claims = jwt.decode(
            token,
            key,  # type: ignore[arg-type]
            algorithms=["ES256", "RS256"],
            audience=cfg.audience,
            issuer=cfg.oidc_issuer,
            leeway=60,
            options={"require": ["exp", "iat", "sub"]},
        )
    except Problem:
        raise
    except jwt.PyJWTError as exc:
        raise _unauthenticated("Token is not valid") from exc

    tid, oid, roles = claims.get("eurus.tid"), claims.get("eurus.oid"), claims.get("eurus.roles")
    if not isinstance(tid, str) or not isinstance(roles, list):
        raise _unauthenticated("Token is missing required claims")
    kept = tuple(r for r in roles if r in ROLES)
    sub = str(claims["sub"])
    if tid == "_platform":
        if "PlatformAdmin" not in kept:
            raise _unauthenticated("Platform token without PlatformAdmin")
        return Auth(sub, kept, None, token)
    try:
        valid_oid = isinstance(oid, str) and str(uuid.UUID(oid)) == oid.lower()
    except ValueError:
        valid_oid = False
    if not is_valid_org_key(tid) or not valid_oid:
        raise _unauthenticated("Token tenant claims are not valid")
    await _assert_active_org(tid, oid)
    return Auth(sub, kept, TenantContext(org_key=tid, org_id=oid, user_id=sub, roles=kept), token)


async def _assert_active_org(org_key: str, org_id: str) -> None:
    cache_key = f"{org_key}:{org_id}"
    if _org_cache.get(cache_key, 0) > time.monotonic():
        return
    async with get_db().pool.connection() as conn:
        cur = await conn.execute(
            "SELECT 1 FROM platform.orgs WHERE org_key = %s AND org_id = %s AND status = 'active'", (org_key, org_id)
        )
        if not await cur.fetchone():
            raise _unauthenticated("Token tenant is not active")
    _org_cache[cache_key] = time.monotonic() + 10


def forget_orgs() -> None:
    """For tests."""
    _org_cache.clear()


def tenant_auth(*allowed_roles: str):
    """Dependency: a valid tenant token, optionally limited to some roles."""

    async def dependency(auth: Annotated[Auth, Depends(authenticate)]) -> Auth:
        if auth.tenant is None:
            raise Problem(403, "EUR-API-0403", "This route needs a tenant token")
        if allowed_roles and not any(r in auth.roles for r in allowed_roles):
            raise Problem(403, "EUR-API-0403", "Your role does not allow this")
        return auth

    return dependency
