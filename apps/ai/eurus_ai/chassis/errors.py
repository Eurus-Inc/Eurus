"""The one way this app reports an error: RFC 9457 application/problem+json, identical to the control plane.

Raise a ``Problem`` anywhere in a request and the handlers below turn it into the standard body. The body's members, the
``type`` URN, the generic codes and the Retry-After rule are the control plane's (chassis/problem.ts and
problem.filter.ts); the shared cases in contracts/conformance/problem.json prove both apps answer the same.

This file also holds ``scrub``: stored error text (logs, ``last_error``) must never carry content or secrets (R13).
"""

import re
from http import HTTPStatus

import psycopg.errors
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg_pool import PoolTimeout
from starlette.exceptions import HTTPException as StarletteHTTPException

from eurus_ai.chassis.logging import current_request_id

# Code used for a plain HTTP error (not one of our Problems), chosen by its status. Every value must exist in
# contracts/errors.json, and the two apps' tables must be the same (tests/test_errors.py checks both).
GENERIC_CODES: dict[int, str] = {
    400: "EUR-API-0400",
    401: "EUR-API-0401",
    403: "EUR-API-0403",
    404: "EUR-API-0404",
    409: "EUR-API-0409",
    412: "EUR-API-0412",
    413: "EUR-API-0413",
    415: "EUR-API-0415",
    422: "EUR-API-0422",
    429: "EUR-API-0429",
    503: "EUR-API-0503",
    504: "EUR-API-0504",
}
UNEXPECTED_CODE = "EUR-API-0500"

# Member names of the standard body. An extension can never use one (a `status` extension would hide the real one).
RESERVED_MEMBERS = frozenset(
    {
        "type",
        "title",
        "status",
        "detail",
        "instance",
        "code",
        "requestId",
        "errors",
        "retryable",
        "retryAfterSeconds",
    }
)


class Problem(Exception):
    """An error with an Eurus code EUR-<AREA>-nnnn. ``detail`` is shown to the client: never put internals in it."""

    def __init__(
        self,
        status: int,
        code: str,
        detail: str,
        *,
        errors: list[dict] | None = None,
        retry_after_seconds: int | None = None,
        extensions: dict[str, str | int | bool] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.errors = errors
        self.retry_after_seconds = retry_after_seconds
        self.extensions = extensions


def unavailable(detail: str, retry_after_seconds: int = 5) -> Problem:
    """503: a temporary problem on our side. The client should retry, not sign in again."""
    return Problem(503, "EUR-API-0503", detail, retry_after_seconds=retry_after_seconds)


def unauthenticated(detail: str = "Authentication required") -> Problem:
    """401: no token, or a token that cannot be trusted. The detail never says which check failed."""
    return Problem(401, "EUR-API-0401", detail)


def forbidden(detail: str = "Not allowed") -> Problem:
    """403: the caller is who they say, but their role does not allow this."""
    return Problem(403, "EUR-API-0403", detail)


def org_disabled() -> Problem:
    """403 for a valid token whose organisation is disabled (MBD §5.9.1, D-5p). Signing in again cannot help."""
    return Problem(403, "EUR-ORG-0403", "This organization is disabled")


def problem_type(code: str) -> str:
    """The problem `type` (decision D-1c): a stable URN clients can switch on, with no promise of a web page."""
    return f"urn:eurus:error:{code}"


def problem_body(
    *,
    status: int,
    code: str,
    detail: str,
    instance: str,
    request_id: str | None,
    errors: list[dict] | None = None,
    retry_after_seconds: int | None = None,
    extensions: dict | None = None,
) -> dict:
    body: dict = {k: v for k, v in (extensions or {}).items() if k not in RESERVED_MEMBERS}
    body.update(
        type=problem_type(code),
        title=_title(status),
        status=status,
        detail=detail,
        instance=instance,
        code=code,
        requestId=request_id,
    )
    if errors:
        body["errors"] = errors
    if retry_after_seconds is not None:
        body["retryable"] = True
        body["retryAfterSeconds"] = retry_after_seconds
    return body


def _title(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "Error"


def problem_response(request: Request, p: Problem) -> JSONResponse:
    headers = {"retry-after": str(p.retry_after_seconds)} if p.retry_after_seconds is not None else None
    body = problem_body(
        status=p.status,
        code=p.code,
        detail=p.detail,
        instance=request.url.path,
        request_id=current_request_id(),
        errors=p.errors,
        retry_after_seconds=p.retry_after_seconds,
        extensions=p.extensions,
    )
    return JSONResponse(body, status_code=p.status, media_type="application/problem+json", headers=headers)


def as_problem(exc: BaseException) -> Problem | None:
    """Database errors that mean "try again", not "bug" (D-5m and R6). Everything else stays unexpected (500)."""
    if isinstance(exc, psycopg.errors.LockNotAvailable):
        # A statement waited longer than lock_timeout (3 s) behind someone else's lock.
        return unavailable("The data is busy right now; try again shortly", 1)
    if isinstance(exc, PoolTimeout):
        # Every connection was busy for the whole pool timeout (5 s): this instance is overloaded or the database is
        # down.
        return unavailable("The database is busy or unreachable; try again shortly", 5)
    if isinstance(exc, psycopg.OperationalError) and exc.sqlstate is None:
        # No SQLSTATE means the connection itself failed (refused, dropped). A statement timeout, a deadlock or a
        # serialization failure has one, and stays an unexpected 500, as in the control plane.
        return unavailable("The database is unreachable; try again shortly", 5)
    return None


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(Problem)
    async def on_problem(request: Request, exc: Problem) -> JSONResponse:
        return problem_response(request, exc)

    @app.exception_handler(StarletteHTTPException)
    async def on_http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = GENERIC_CODES.get(exc.status_code, UNEXPECTED_CODE)
        return problem_response(request, Problem(exc.status_code, code, str(exc.detail)))

    @app.exception_handler(RequestValidationError)
    async def on_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"pointer": "/" + "/".join(str(p) for p in e["loc"]), "code": e["type"], "message": e["msg"]}
            for e in exc.errors()
        ]
        return problem_response(request, Problem(400, "EUR-API-0400", "Request validation failed", errors=errors))

    # Unexpected errors (and database errors that mean "try again") are answered by the request middleware
    # (middleware.py), which sits outside these handlers and so can always add the request id.


# ---------------------------------------------------------------------------------------------- stored error text

MAX_ERROR_TEXT = 2_000
_BASE64_RUN = re.compile(r"[A-Za-z0-9+/=_-]{101,}")
_URL_CREDENTIALS = re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@")


def scrub(text: str, limit: int = MAX_ERROR_TEXT) -> str:
    """Makes error text safe to store or log (R13, MBD §15.2.8).

    - Base64-looking runs over 100 characters (an image, a document page, a token) become "[base64 removed]".
    - Passwords in URLs (postgresql://user:secret@host) become "***".
    - The result is capped, so one huge message cannot fill a log line or a database column.
    """
    text = _BASE64_RUN.sub("[base64 removed]", text)
    text = _URL_CREDENTIALS.sub(lambda m: f"{m.group('scheme')}***@", text)
    return text if len(text) <= limit else text[: limit - 1] + "…"
