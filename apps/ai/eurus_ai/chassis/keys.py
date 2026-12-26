"""The sign-in provider's public keys (its "JWKS" key list), kept so a provider outage does not log everybody out.

The same rules and numbers as the control plane (chassis/jwks.ts, decision 0011):
  - refresh every 10 minutes; if a refresh fails, keep using the last good list for up to 1 hour after it was fetched;
  - after a failed fetch, do not try again for 10 s (requests use the old keys or fail fast meanwhile);
  - only one fetch runs at a time, however many requests are waiting;
  - a token signed with a key id we have not seen causes one early refresh (the provider rotated its keys), at most once
    per 30 s, so a stream of junk tokens cannot make us hammer the provider;
  - with no usable keys at all, KeysUnavailableError: the caller answers 503 "try later", never 401.

PyJWT's own key-list client is not used: its fetch errors are subclasses of "invalid token", so an outage would look
like a bad token (gap L1 in the step 5 design). PyJWT only checks the signature with the key it is given.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import load_pem_public_key

log = logging.getLogger("eurus_ai.keys")

REFRESH_S = 10 * 60
MAX_STALE_S = 60 * 60
BACKOFF_S = 10
COOLDOWN_S = 30
FETCH_TIMEOUT_S = 5

# Which kind of key each allowed algorithm needs. Only these two: this also rules out "none" and shared-secret HS*.
_KTY = {"ES256": "EC", "RS256": "RSA"}


class KeysUnavailableError(Exception):
    """The keys could not be obtained. Our side (or the provider's) is at fault, not the caller's token."""


class NoMatchingKeyError(Exception):
    """The token names a key we do not have (after one early refresh). The token is at fault: 401."""


Fetcher = Callable[[str], Awaitable[dict]]


async def fetch_jwks(url: str) -> dict:
    """Fetches and sanity-checks a key list. Anything that is not ``{"keys": [...]}`` counts as a failed fetch."""
    async with httpx.AsyncClient(timeout=FETCH_TIMEOUT_S) as client:
        res = await client.get(url, headers={"accept": "application/json"})
    if res.status_code != 200:
        raise RuntimeError(f"HTTP {res.status_code}")
    body = res.json()
    if not isinstance(body, dict) or not isinstance(body.get("keys"), list):
        raise RuntimeError("not a key set")
    return body


def _usable(jwk: dict) -> tuple[str | None, str, Any] | None:
    """(kid, kty, key) for a signing key we can use, or None for one we skip (encryption keys, unknown types)."""
    if jwk.get("use") not in (None, "sig") or jwk.get("kty") not in ("EC", "RSA"):
        return None
    try:
        return jwk.get("kid"), jwk["kty"], jwt.PyJWK(jwk).key
    except Exception:  # noqa: BLE001 - a malformed entry is skipped, the rest of the list still works
        return None


def _pick(keys: list[tuple[str | None, str, Any]], kid: str | None, alg: str) -> Any:
    """The key for this token: same key id (when the token names one) and the right key type for its algorithm."""
    candidates = [k for k in keys if k[1] == _KTY[alg] and (kid is None or k[0] == kid)]
    if not candidates:
        raise NoMatchingKeyError("no key matches the token")
    if len(candidates) > 1:
        # Several keys could have signed it and the token does not say which: refuse rather than try them all.
        raise NoMatchingKeyError("several keys match the token")
    return candidates[0][2]


class StaticKey:
    """One fixed public key (PEM), for local work and tests. Used only when no key-list URL is configured."""

    def __init__(self, pem: str) -> None:
        key = load_pem_public_key(pem.encode())
        if isinstance(key, ec.EllipticCurvePublicKey):
            self._kty = "EC"
        elif isinstance(key, rsa.RSAPublicKey):
            self._kty = "RSA"
        else:
            raise ValueError("the public key must be an EC or RSA key")
        self._key = key

    async def get_key(self, kid: str | None, alg: str) -> Any:
        if _KTY[alg] != self._kty:
            raise NoMatchingKeyError("the key does not fit the token's algorithm")
        return self._key

    def age_seconds(self) -> int | None:
        return None


class ResilientKeySet:
    def __init__(
        self,
        url: str,
        fetcher: Fetcher = fetch_jwks,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = url
        self._fetch = fetcher
        self._now = now
        self._keys: list[tuple[str | None, str, Any]] | None = None
        self._fetched_at = 0.0
        self._last_failure_at = float("-inf")
        self._last_forced_at = float("-inf")
        self._in_flight: asyncio.Task | None = None

    async def get_key(self, kid: str | None, alg: str) -> Any:
        """The key for a token's header. Raises KeysUnavailableError (503) or NoMatchingKeyError (401)."""
        if self._keys is None or self._now() - self._fetched_at >= REFRESH_S:
            await self._refresh(forced=False)
        self._assert_usable()
        try:
            return _pick(self._keys, kid, alg)  # type: ignore[arg-type]
        except NoMatchingKeyError:
            # An unknown key id may mean the provider rotated its keys since our last fetch: look once more.
            if self._now() - self._last_forced_at >= COOLDOWN_S:
                self._last_forced_at = self._now()
                await self._refresh(forced=True)
                self._assert_usable()
                return _pick(self._keys, kid, alg)  # type: ignore[arg-type]
            raise

    async def warm(self) -> None:
        """Fetches once at start-up. A failure is not fatal: tokens get 503 until a fetch succeeds."""
        await self._refresh(forced=True)

    def age_seconds(self) -> int | None:
        """How old the cached list is, for the readiness details; None if nothing was ever fetched."""
        return None if self._keys is None else int(self._now() - self._fetched_at)

    def _assert_usable(self) -> None:
        if self._keys is None:
            raise KeysUnavailableError("signing keys unavailable: never fetched")
        if self._now() - self._fetched_at > MAX_STALE_S:
            raise KeysUnavailableError("signing keys unavailable: last good keys are too old")

    async def _refresh(self, forced: bool) -> None:
        """Fetches new keys unless a fetch failed very recently. Never raises: a failure keeps the old keys."""
        if not forced and self._now() - self._last_failure_at < BACKOFF_S:
            return
        if self._in_flight is None:
            self._in_flight = asyncio.ensure_future(self._do_refresh())
        task = self._in_flight
        # shield: one waiting request that is cancelled must not cancel the fetch the others are waiting for.
        await asyncio.shield(task)

    async def _do_refresh(self) -> None:
        try:
            body = await self._fetch(self._url)
            keys = [k for k in (_usable(j) for j in body["keys"] if isinstance(j, dict)) if k is not None]
            self._keys = keys
            self._fetched_at = self._now()
        except Exception as err:  # noqa: BLE001 - any failure means "keep the old keys"
            self._last_failure_at = self._now()
            if self._keys is not None:
                age = int(self._now() - self._fetched_at)
                log.warning("key list refresh failed, still using keys fetched %ss ago: %s", age, err)
            else:
                log.warning("key list fetch failed and no keys are cached: %s", err)
        finally:
            self._in_flight = None
