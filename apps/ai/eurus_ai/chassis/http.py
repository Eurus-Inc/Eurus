"""One shared outbound HTTP client per process (decision 0015, D-5o; MBD §5.9.5 Table A).

Rules:
  - ONE client, created at start-up and closed at shutdown. Never a client per request: each new client pays for new
    connections and TLS handshakes (the latency rule in docs/ARCHITECTURE.md).
  - Every call has a timeout: connect 1 s, whole request 5 s by default; a call may pass its own.
  - Retries only where repeating is safe: GET, HEAD, OPTIONS, PUT and DELETE, and POST only with an Idempotency-Key.
    Retried on connection failures, 502, 503, 504, and 429 when Retry-After is at most 2 s. At most 2 retries, with
    "full jitter" back-off (a random wait up to 100 ms, 200 ms, ... capped at 1 s), so many clients that failed together
    do not all retry at the same moment.
  - Deadlines: a request that arrived with ``x-eurus-deadline`` (epoch milliseconds) must finish by then, so every call
    made while handling it gets at most the time that is left (minus 50 ms to answer), the header is passed on, and no
    retry starts when under 200 ms remain.
Model providers do NOT use this client: the gateway (step 6) has its own, with the MBD's provider timeouts. Circuit
breaker and bulkhead come with step 9, when the orchestrator calls several services.
"""

import asyncio
import random
import time
from contextvars import ContextVar

import httpx

from eurus_ai.chassis.settings import HttpSettings

DEADLINE_HEADER = "x-eurus-deadline"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})
RETRY_STATUSES = frozenset({502, 503, 504})
BACKOFF_BASE_S = 0.1
BACKOFF_CAP_S = 1.0
MIN_TIME_FOR_RETRY_S = 0.2
ANSWER_MARGIN_S = 0.05
MAX_RETRY_AFTER_S = 2.0

# Wall-clock time (seconds since 1970) by which the current request must be answered, or None.
_deadline: ContextVar[float | None] = ContextVar("eurus_deadline", default=None)


class DeadlineExceeded(Exception):
    """No time is left before the caller's deadline; the call was not made (or not retried)."""


def set_deadline_from_header(value: str | None) -> None:
    """Honours an incoming deadline. A malformed value is ignored; a past one means "no time left".

    A caller can only make our budget SHORTER this way, never longer: our own timeouts still apply.
    """
    # At most 16 digits (epoch milliseconds have 13): a huge number would overflow the float conversion below.
    if not value or len(value) > 16 or not value.isdigit():
        return
    _deadline.set(int(value) / 1000)


def remaining_seconds() -> float | None:
    at = _deadline.get()
    return None if at is None else at - time.time()


def _retry_after(res: httpx.Response) -> float | None:
    raw = res.headers.get("retry-after")
    try:
        return float(raw) if raw is not None else None
    except ValueError:
        return None


class HttpClient:
    def __init__(self, settings: HttpSettings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._settings = settings
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(settings.timeout_ms / 1000, connect=settings.connect_timeout_ms / 1000),
            transport=transport,
            follow_redirects=False,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def request(
        self,
        method: str,
        url: str,
        *,
        timeout_s: float | None = None,
        idempotency_key: str | None = None,
        headers: dict[str, str] | None = None,
        **kwargs,
    ) -> httpx.Response:
        method = method.upper()
        headers = dict(headers or {})
        if idempotency_key:
            headers["idempotency-key"] = idempotency_key
        retryable = method in SAFE_METHODS or (method == "POST" and idempotency_key is not None)
        own_timeout = timeout_s if timeout_s is not None else self._settings.timeout_ms / 1000
        attempt = 0
        while True:
            budget = own_timeout
            left = remaining_seconds()
            if left is not None:
                budget = min(own_timeout, left - ANSWER_MARGIN_S)
                if budget <= 0:
                    raise DeadlineExceeded("no time left before the caller's deadline")
                headers[DEADLINE_HEADER] = str(int(_deadline.get() * 1000))  # type: ignore[operator]
            try:
                res = await self._client.request(
                    method,
                    url,
                    headers=headers,
                    timeout=httpx.Timeout(budget, connect=min(budget, self._settings.connect_timeout_ms / 1000)),
                    **kwargs,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if not self._may_retry(retryable, attempt, None):
                    raise
            else:
                wait = None
                if res.status_code == 429:
                    wait = _retry_after(res)
                    if wait is None or wait > MAX_RETRY_AFTER_S:
                        return res
                elif res.status_code not in RETRY_STATUSES:
                    return res
                if not self._may_retry(retryable, attempt, wait):
                    return res
                await res.aclose()
                if wait is not None:
                    await asyncio.sleep(wait)
                    attempt += 1
                    continue
            # Full jitter: a random wait between 0 and the exponential step.
            await asyncio.sleep(random.uniform(0, min(BACKOFF_CAP_S, BACKOFF_BASE_S * 2**attempt)))
            attempt += 1

    def _may_retry(self, retryable: bool, attempt: int, wait: float | None) -> bool:
        if not retryable or attempt >= self._settings.retries:
            return False
        left = remaining_seconds()
        needed = MIN_TIME_FOR_RETRY_S + (wait or 0)
        return left is None or left >= needed

    async def get(self, url: str, **kwargs) -> httpx.Response:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs) -> httpx.Response:
        return await self.request("POST", url, **kwargs)
