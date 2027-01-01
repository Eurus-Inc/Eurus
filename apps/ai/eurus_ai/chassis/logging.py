"""JSON logs with the MBD's field names (§5.9.10), the same as the control plane (decision 0015, D-5n).

One JSON object per line, so a log tool can search by field, and one query works for both apps:
  - timestamp, level, service, version, env, region, scope, msg;
  - request_id, tenant (the org key, never a name) and user_id of the current request or job;
  - allow-listed fields a caller passes with ``extra={"fields": {...}}``.
trace_id and span_id are added when tracing (OpenTelemetry) lands in a later step.

The extra fields are a FIXED list. An unknown one is dropped, so a typo or a careless ``**request_body`` cannot put a
prompt, a document or a secret into the logs (R13). Messages are scrubbed too (long base64 runs, URL passwords).

Request id, tenant and user live in context variables. asyncio copies them into every task and into
``asyncio.to_thread`` calls, so a line written deep inside a request, or from a helper thread, still carries them.
"""

import json
import logging
import sys
import time
from contextvars import ContextVar
from dataclasses import dataclass

_request_id: ContextVar[str | None] = ContextVar("eurus_request_id", default=None)
_tenant: ContextVar[str | None] = ContextVar("eurus_tenant", default=None)
_user_id: ContextVar[str | None] = ContextVar("eurus_user_id", default=None)

ALLOWED_FIELDS = (
    "method",
    "path",
    "status",
    "duration_ms",
    "ip",
    "module",
    "tenants_failed",
    "event_id",
    "consumer",
    "attempts",
    "role",
    # Model calls (the gateway's usage line): ids, counts and times, never the text of a call.
    "usage_id",
    "model_class",
    "deployment",
    "purpose",
    "outcome",
    "input_tokens",
    "output_tokens",
    "latency_ms",
    "ttft_ms",
    "error_code",
    # Ingestion (step 7) and periodic jobs: ids and stages, never document text.
    "document_id",
    "dataset_id",
    "job_id",
    "stage",
    "job",
    "security",
    # Retrieval (step 8): ids, counts, the kind of search and why it was empty, never the question.
    "query_id",
    "search_mode",
    "search_form",
    "result_count",
    "no_context_reason",
    # Orchestrator (decision 0020): which turn, from where, how its reply left; never the question or the chat id.
    "turn_id",
    "surface",
    "delivery",
    "channel",
)

_LEVEL_NAMES = {logging.DEBUG: "debug", logging.INFO: "info", logging.WARNING: "warn", logging.ERROR: "error"}
_LEVELS = {"debug": logging.DEBUG, "info": logging.INFO, "warn": logging.WARNING, "error": logging.ERROR}


def current_request_id() -> str | None:
    return _request_id.get()


def start_request_context(request_id: str) -> None:
    """A new request (or job run) starts: its own id, and no tenant or user until auth has checked the token."""
    _request_id.set(request_id)
    _tenant.set(None)
    _user_id.set(None)


def set_request_context(request_id: str | None = None, tenant: str | None = None, user_id: str | None = None) -> None:
    """Sets what later log lines in this request (or job) carry. Only the values given are changed.

    For LOGS only: authorization never reads these. The tenant for data access still comes only from a TenantContext.
    """
    if request_id is not None:
        _request_id.set(request_id)
    if tenant is not None:
        _tenant.set(tenant)
    if user_id is not None:
        _user_id.set(user_id)


@dataclass(frozen=True, slots=True)
class LogSource:
    """Who is writing: stamped on every line, so several apps and environments can share one log store."""

    service: str
    version: str
    env: str
    region: str


class JsonFormatter(logging.Formatter):
    def __init__(self, source: LogSource) -> None:
        super().__init__()
        self._source = source

    def format(self, record: logging.LogRecord) -> str:
        # Imported here: errors.py imports this module, and scrub lives there.
        from eurus_ai.chassis.errors import scrub

        msg = record.getMessage()
        if record.exc_info:
            # The stack is the most useful part of an error line; it is kept, but scrubbed like the message.
            msg = f"{msg}\n{self.formatException(record.exc_info)}"
        line: dict = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": _LEVEL_NAMES.get(record.levelno, "error" if record.levelno > logging.ERROR else "debug"),
            "service": self._source.service,
            "version": self._source.version,
            "env": self._source.env,
            "region": self._source.region,
            "scope": record.name,
            "msg": scrub(msg, 8_000),
        }
        for key, var in (("request_id", _request_id), ("tenant", _tenant), ("user_id", _user_id)):
            value = var.get()
            if value:
                line[key] = value
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            for key in ALLOWED_FIELDS:
                if fields.get(key) is not None:
                    line[key] = fields[key]
        return json.dumps(line, ensure_ascii=False, default=str)


def configure_logging(level: str, source: LogSource, stream=None) -> None:
    """Sends every log line of the process (ours, Uvicorn's, libraries') through the JSON formatter."""
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter(source))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(_LEVELS[level])
    # Uvicorn installs its own handlers; route them through ours instead. Its access log is replaced by our own
    # one-line-per-request log (main.py), which knows the request id and skips health checks.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers[:] = []
        logger.propagate = True
    logging.getLogger("uvicorn.access").disabled = True
    # The pool logs every failed connection attempt at warning; one line from us per failure is enough.
    logging.getLogger("psycopg.pool").setLevel(max(_LEVELS[level], logging.ERROR))
