"""What happens to every request before and after its route (the twin of the control plane's bootstrap.ts
hooks).

  - Request id (decision D-1g): a caller's X-Request-Id is kept only if it looks like an id (8-128 letters, digits and .
    _ : -); anything else is replaced by a new UUIDv7, so a caller cannot inject newlines or huge text into our logs.
    The id goes back in the X-Request-Id response header and into every log line of the request.
  - Deadline: an incoming x-eurus-deadline bounds the outbound calls made for this request (http.py).
  - A request with a body but no credentials (POST, PUT, PATCH without Authorization) is refused with 401 before the
    body is read, so an anonymous caller cannot make us buffer a large upload.
  - One access-log line per request: method, path (without the query string, which can carry search terms), status,
    duration. Health checks are skipped: they would flood the log.

Written as plain ASGI (not Starlette's BaseHTTPMiddleware), so streamed answers (step 9) pass through untouched.
"""

import json
import logging
import re
import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from eurus_ai.chassis.errors import Problem, as_problem, problem_body
from eurus_ai.chassis.http import DEADLINE_HEADER, set_deadline_from_header
from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.logging import start_request_context

log = logging.getLogger("eurus_ai.http")

_SAFE_REQUEST_ID = re.compile(r"[A-Za-z0-9._:-]{8,128}")


def request_id_from(value: str | None) -> str:
    return value if value is not None and _SAFE_REQUEST_ID.fullmatch(value) else uuid7()


class RequestMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope.get("headers", [])}
        request_id = request_id_from(headers.get("x-request-id"))
        start_request_context(request_id)
        started = time.monotonic()
        path = scope.get("path", "")
        status = 500
        started_response = False

        async def send_with_id(message: Message) -> None:
            nonlocal status, started_response
            if message["type"] == "http.response.start":
                started_response = True
                status = message["status"]
                message.setdefault("headers", [])
                message["headers"] = [*message["headers"], (b"x-request-id", request_id.encode())]
            await send(message)

        try:
            # Inside the try: whatever a caller puts in a header, the answer is still problem+json with the id.
            set_deadline_from_header(headers.get(DEADLINE_HEADER))
            if scope["method"] in ("POST", "PUT", "PATCH") and "authorization" not in headers:
                await _send_problem(
                    scope, request_id, send_with_id, Problem(401, "EUR-API-0401", "Authentication required")
                )
                return
            await self.app(scope, receive, send_with_id)
        except Exception as exc:  # noqa: BLE001 - every error still gets a problem+json answer with the request id
            known = as_problem(exc)
            if known is not None:
                log.warning("database not available for a request: %s", type(exc).__name__)
            else:
                # The real error may contain internals: log it in full, tell the client nothing.
                log.error("unhandled error", exc_info=exc)
            if not started_response:
                await _send_problem(
                    scope, request_id, send_with_id, known or Problem(500, "EUR-API-0500", "Unexpected error")
                )
        finally:
            if not path.startswith("/healthz/"):
                log.info(
                    "request finished",
                    extra={
                        "fields": {
                            "method": scope["method"],
                            "path": path,
                            "status": status,
                            "duration_ms": round((time.monotonic() - started) * 1000),
                        }
                    },
                )


async def _send_problem(scope: Scope, request_id: str, send: Send, p: Problem) -> None:
    body = json.dumps(
        problem_body(
            status=p.status,
            code=p.code,
            detail=p.detail,
            instance=scope.get("path", ""),
            request_id=request_id,
            retry_after_seconds=p.retry_after_seconds,
        )
    ).encode()
    headers = [(b"content-type", b"application/problem+json"), (b"content-length", str(len(body)).encode())]
    if p.retry_after_seconds is not None:
        headers.append((b"retry-after", str(p.retry_after_seconds).encode()))
    await send({"type": "http.response.start", "status": p.status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
