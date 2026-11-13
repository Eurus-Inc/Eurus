"""Renders every error as RFC 9457 application/problem+json."""

import logging
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

log = logging.getLogger(__name__)

_GENERIC_CODES = {
    400: "EUR-API-0400",
    401: "EUR-API-0401",
    403: "EUR-API-0403",
    404: "EUR-API-0404",
    409: "EUR-API-0409",
    412: "EUR-API-0412",
    422: "EUR-API-0422",
    429: "EUR-API-0429",
    503: "EUR-API-0503",
    504: "EUR-API-0504",
}


def _problem(request: Request, status: int, detail: str, errors: list | None = None) -> JSONResponse:
    body = {
        "type": "about:blank",
        "title": HTTPStatus(status).phrase,
        "status": status,
        "detail": detail,
        "instance": request.url.path,
        "code": _GENERIC_CODES.get(status, "EUR-API-0500"),
        "requestId": request.headers.get("x-request-id"),
    }
    if errors:
        body["errors"] = errors
    return JSONResponse(body, status_code=status, media_type="application/problem+json")


class Problem(Exception):
    """An error with an Eurus code (EUR-<AREA>-nnnn); rendered as problem+json."""

    def __init__(self, status: int, code: str, detail: str, errors: list[dict] | None = None) -> None:
        super().__init__(detail)
        self.status, self.code, self.detail, self.errors = status, code, detail, errors


def problem_body(request: Request, status: int, code: str, detail: str, errors: list[dict] | None = None) -> dict:
    body = {
        "type": "about:blank",
        "title": HTTPStatus(status).phrase,
        "status": status,
        "detail": detail,
        "instance": request.url.path,
        "code": code,
        "requestId": request.headers.get("x-request-id"),
    }
    if errors:
        body["errors"] = errors
    return body


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(Problem)
    async def eurus_problem(request: Request, exc: Problem) -> JSONResponse:
        return JSONResponse(
            problem_body(request, exc.status, exc.code, exc.detail, exc.errors),
            status_code=exc.status,
            media_type="application/problem+json",
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return _problem(request, exc.status_code, str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"pointer": "/" + "/".join(str(p) for p in e["loc"]), "code": e["type"], "message": e["msg"]}
            for e in exc.errors()
        ]
        return _problem(request, 400, "Request validation failed", errors)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        # Never leak internals for unexpected errors.
        log.exception("unhandled error", exc_info=exc)
        return _problem(request, 500, "Unexpected error")
