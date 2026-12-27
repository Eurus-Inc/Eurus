"""Process settings, read once from environment variables (decision 0015; rule R8, "fail closed on configuration").

The rule is the control plane's (chassis/config.ts, decision D-1o): strict unless told otherwise. Every required value
must be set and pass its check, or start-up stops with ONE error that lists every problem. Laptop defaults (a local
database, a dev issuer) are used only with EURUS_DEV_DEFAULTS=1, which the Makefile and the tests set. Without that
switch a forgotten variable stops the process instead of silently running a production box on laptop values.

Names: settings shared with the control plane use EURUS_PLATFORM_*; settings of this app use EURUS_AI_*.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

Role = Literal["api", "worker", "migrate"]
LogLevel = Literal["debug", "info", "warn", "error"]

ROLES: tuple[Role, ...] = ("api", "worker", "migrate")
LOG_LEVELS: tuple[LogLevel, ...] = ("debug", "info", "warn", "error")

# Used only with EURUS_DEV_DEFAULTS=1. Outside dev mode every one of them is refused, even if set on purpose.
DEV_POSTGRES_URL = "postgresql://eurus:eurus@localhost:5432/eurus"
DEV_ISSUER = "http://dev-issuer"

# Deployed environments where laptop defaults are never allowed, even if the switch is set by mistake.
_PROTECTED_ENVIRONMENTS = {"prod", "prd", "production", "civic"}

# A statement is cancelled after this long, per role (D-5m): the api answers people, so it is short like the control
# plane; the worker runs bigger writes; migrations are never cut off half-way.
_STATEMENT_TIMEOUT_MS: dict[Role, int] = {"api": 15_000, "worker": 60_000, "migrate": 0}


class SettingsError(Exception):
    """The settings cannot be used. The message lists every problem, so an operator fixes them all in one go."""


@dataclass(frozen=True, slots=True)
class DbSettings:
    pool_max: int
    session_pool_max: int
    pool_timeout_ms: int
    connect_timeout_ms: int
    statement_timeout_ms: int
    lock_timeout_ms: int
    idle_in_transaction_timeout_ms: int


@dataclass(frozen=True, slots=True)
class HttpSettings:
    connect_timeout_ms: int
    timeout_ms: int
    retries: int


@dataclass(frozen=True, slots=True)
class Settings:
    role: Role
    port: int
    # Where the database is. The request pool uses postgres_url; the session pool (session locks, LISTEN) uses
    # session_dsn, which must reach PostgreSQL directly even if a transaction pooler is put in front later (D-5l).
    postgres_url: str
    session_dsn: str
    oidc_issuer: str
    audience: str
    jwks_url: str | None
    jwt_public_key_pem: str | None
    max_token_age_seconds: int
    environment: str
    region: str
    version: str
    db: DbSettings
    http: HttpSettings
    shutdown_grace_ms: int
    threads_max: int
    processes_max: int
    log_level: LogLevel
    background_disabled: bool
    dev_defaults: bool
    # The folder of uploaded files, shared with the control plane (EURUS_PLATFORM_OBJECT_DIR, D-7t). Read only.
    object_dir: str
    # How long one read from it may take (EURUS_PLATFORM_OBJECT_READ_TIMEOUT_MS): a hung network disk must not hold a
    # worker for ever.
    object_read_timeout_ms: int


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Reads and checks every setting. Raises SettingsError listing every problem found."""
    env = os.environ if env is None else env
    problems: list[str] = []
    dev = env.get("EURUS_DEV_DEFAULTS") == "1"

    def required(name: str, dev_value: str) -> str:
        value = env.get(name)
        if value:
            return value
        if dev:
            return dev_value
        problems.append(f"{name} must be set (or set EURUS_DEV_DEFAULTS=1 on a developer machine)")
        return ""

    def integer(name: str, fallback: int, low: int, high: int) -> int:
        raw = env.get(name)
        if raw is None or raw == "":
            return fallback
        try:
            n = int(raw, 10)
        except ValueError:
            n = None
        if n is None or n < low or n > high:
            problems.append(f'{name} must be a whole number from {low} to {high} (got "{raw}")')
            return fallback
        return n

    role = env.get("EURUS_AI_ROLE", "api")
    if role not in ROLES:
        problems.append(f'EURUS_AI_ROLE must be one of {", ".join(ROLES)} (got "{role}")')
        role = "api"

    environment = required("EURUS_PLATFORM_ENVIRONMENT", "dev")
    if dev and environment in _PROTECTED_ENVIRONMENTS:
        problems.append(f"EURUS_DEV_DEFAULTS=1 is not allowed when EURUS_PLATFORM_ENVIRONMENT={environment}")

    postgres_url = required("EURUS_PLATFORM_POSTGRES_URL", DEV_POSTGRES_URL)
    if not dev and postgres_url == DEV_POSTGRES_URL:
        problems.append("EURUS_PLATFORM_POSTGRES_URL must not be the development value")

    # Only the api role checks tokens, so only it needs an issuer and a key source.
    needs_tokens = role == "api"
    oidc_issuer = (
        required("EURUS_PLATFORM_OIDC_ISSUER", DEV_ISSUER)
        if needs_tokens
        else env.get("EURUS_PLATFORM_OIDC_ISSUER", DEV_ISSUER)
    )
    jwks_url = env.get("EURUS_PLATFORM_OIDC_JWKS_URL") or None
    pem = env.get("EURUS_PLATFORM_JWT_PUBLIC_KEY") or None
    key_file = env.get("EURUS_PLATFORM_JWT_PUBLIC_KEY_FILE")
    if not pem and key_file:
        try:
            with open(key_file, encoding="utf-8") as f:
                pem = f.read()
        except OSError:
            problems.append(f"EURUS_PLATFORM_JWT_PUBLIC_KEY_FILE cannot be read: {key_file}")
    # Without a way to check signatures every request would be refused, so stop at start-up instead. In dev mode the api
    # starts and answers 503 to signed requests until a key is configured (same as the control plane).
    if needs_tokens and not dev and not jwks_url and not pem:
        problems.append("EURUS_PLATFORM_OIDC_JWKS_URL (or EURUS_PLATFORM_JWT_PUBLIC_KEY / _FILE) must be set")

    log_level = env.get("EURUS_AI_LOG_LEVEL", "info")
    if log_level not in LOG_LEVELS:
        problems.append(f"EURUS_AI_LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}")
        log_level = "info"

    db = DbSettings(
        pool_max=integer("EURUS_AI_DB_POOL_MAX", 10, 1, 200),
        session_pool_max=integer("EURUS_AI_DB_SESSION_POOL_MAX", 2, 1, 20),
        pool_timeout_ms=integer("EURUS_AI_DB_POOL_TIMEOUT_MS", 30_000 if role == "migrate" else 5_000, 100, 600_000),
        connect_timeout_ms=integer("EURUS_AI_DB_CONNECT_TIMEOUT_MS", 3_000, 1_000, 120_000),
        statement_timeout_ms=integer("EURUS_AI_DB_STATEMENT_TIMEOUT_MS", _STATEMENT_TIMEOUT_MS[role], 0, 3_600_000),
        lock_timeout_ms=integer("EURUS_AI_DB_LOCK_TIMEOUT_MS", 30_000 if role == "migrate" else 3_000, 100, 600_000),
        idle_in_transaction_timeout_ms=integer(
            "EURUS_AI_DB_IDLE_IN_TX_TIMEOUT_MS", 0 if role == "migrate" else 30_000, 0, 3_600_000
        ),
    )
    http = HttpSettings(
        connect_timeout_ms=integer("EURUS_AI_HTTP_CONNECT_TIMEOUT_MS", 1_000, 50, 60_000),
        timeout_ms=integer("EURUS_AI_HTTP_TIMEOUT_MS", 5_000, 100, 600_000),
        retries=integer("EURUS_AI_HTTP_RETRIES", 2, 0, 5),
    )

    # Uploaded files (D-7t). The worker reads them, so outside dev mode it must be told where they are: a silent
    # default there would turn every document into "file missing" with no hint why.
    object_dir = env.get("EURUS_PLATFORM_OBJECT_DIR") or ""
    if not object_dir:
        if dev or role != "worker":
            object_dir = ".data/objects"  # the control plane's default, so one laptop folder serves both apps
        else:
            problems.append("EURUS_PLATFORM_OBJECT_DIR must be set for the worker (the uploaded-file folder)")

    settings = Settings(
        role=role,  # type: ignore[arg-type]
        port=integer("EURUS_AI_PORT", 8090, 1, 65_535),
        postgres_url=postgres_url,
        session_dsn=env.get("EURUS_PLATFORM_PG_SESSION_DSN") or postgres_url,
        oidc_issuer=oidc_issuer,
        audience=env.get("EURUS_PLATFORM_AUDIENCE", "eurus-api"),
        jwks_url=jwks_url,
        jwt_public_key_pem=pem,
        max_token_age_seconds=integer("EURUS_PLATFORM_MAX_TOKEN_AGE_SECONDS", 3600, 60, 86_400),
        environment=environment,
        region=env.get("EURUS_PLATFORM_REGION") or "local",
        version=env.get("EURUS_PLATFORM_VERSION") or "0.0.0",
        db=db,
        http=http,
        shutdown_grace_ms=integer("EURUS_AI_SHUTDOWN_GRACE_MS", 25_000, 0, 600_000),
        threads_max=integer("EURUS_AI_THREADS_MAX", 16, 1, 256),
        processes_max=integer("EURUS_AI_PROCESSES_MAX", 0, 0, 64),
        log_level=log_level,  # type: ignore[arg-type]
        background_disabled=env.get("EURUS_AI_BACKGROUND_DISABLED") == "1",
        dev_defaults=dev,
        object_dir=object_dir,
        object_read_timeout_ms=integer("EURUS_PLATFORM_OBJECT_READ_TIMEOUT_MS", 30_000, 1_000, 600_000),
    )
    if problems:
        raise SettingsError("Invalid configuration:\n  - " + "\n  - ".join(problems))
    return settings


_cached: Settings | None = None


def get_settings() -> Settings:
    """The settings of this process, read once. A setting changed later would apply to some requests and not others."""
    global _cached
    if _cached is None:
        _cached = load_settings()
    return _cached


def reset_settings_for_tests() -> None:
    """FOR TESTS ONLY: forget the cached settings, so the next get_settings() reads the environment again."""
    global _cached
    _cached = None
