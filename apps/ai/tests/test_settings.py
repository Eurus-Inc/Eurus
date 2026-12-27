"""Settings fail closed (R8): outside dev mode a missing or development value stops start-up, listing every problem."""

import pytest

from eurus_ai.chassis.settings import SettingsError, load_settings

PROD = {
    "EURUS_PLATFORM_ENVIRONMENT": "prod",
    "EURUS_PLATFORM_POSTGRES_URL": "postgresql://app:secret@db.internal:5432/eurus",
    "EURUS_PLATFORM_OIDC_ISSUER": "https://issuer.example",
    "EURUS_PLATFORM_OIDC_JWKS_URL": "https://issuer.example/jwks",
    "EURUS_PLATFORM_OBJECT_DIR": "/data/objects",
}


def test_a_complete_production_environment_loads_with_the_designed_defaults():
    s = load_settings(PROD)
    assert s.role == "api" and s.port == 8090
    assert s.db.statement_timeout_ms == 15_000 and s.db.lock_timeout_ms == 3_000
    assert s.db.idle_in_transaction_timeout_ms == 30_000 and s.db.pool_max == 10 and s.db.session_pool_max == 2
    assert s.session_dsn == s.postgres_url, "the session pool defaults to the same database"
    assert (s.http.connect_timeout_ms, s.http.timeout_ms, s.http.retries) == (1_000, 5_000, 2)
    assert s.shutdown_grace_ms == 25_000 and s.max_token_age_seconds == 3600
    with pytest.raises(AttributeError):
        s.role = "worker"  # frozen: a setting cannot change after start-up


def test_statement_limits_depend_on_the_role():
    assert load_settings({**PROD, "EURUS_AI_ROLE": "worker"}).db.statement_timeout_ms == 60_000
    migrate = load_settings({**PROD, "EURUS_AI_ROLE": "migrate"}).db
    assert migrate.statement_timeout_ms == 0 and migrate.idle_in_transaction_timeout_ms == 0
    assert migrate.lock_timeout_ms == 30_000


def test_every_problem_is_reported_at_once():
    with pytest.raises(SettingsError) as err:
        load_settings({"EURUS_AI_ROLE": "nope", "EURUS_AI_DB_POOL_MAX": "abc"})
    text = str(err.value)
    for name in (
        "EURUS_AI_ROLE",
        "EURUS_PLATFORM_ENVIRONMENT",
        "EURUS_PLATFORM_POSTGRES_URL",
        "EURUS_PLATFORM_OIDC_ISSUER",
        "EURUS_PLATFORM_OIDC_JWKS_URL",
        "EURUS_AI_DB_POOL_MAX",
    ):
        assert name in text, name


def test_development_values_and_the_dev_switch_are_refused_where_they_do_not_belong():
    with pytest.raises(SettingsError, match="must not be the development value"):
        load_settings({**PROD, "EURUS_PLATFORM_POSTGRES_URL": "postgresql://eurus:eurus@localhost:5432/eurus"})
    for env in ("prod", "civic"):
        with pytest.raises(SettingsError, match="EURUS_DEV_DEFAULTS=1 is not allowed"):
            load_settings({**PROD, "EURUS_PLATFORM_ENVIRONMENT": env, "EURUS_DEV_DEFAULTS": "1"})


def test_only_the_api_needs_a_key_source():
    worker = {k: v for k, v in PROD.items() if k not in ("EURUS_PLATFORM_OIDC_JWKS_URL", "EURUS_PLATFORM_OIDC_ISSUER")}
    assert load_settings({**worker, "EURUS_AI_ROLE": "worker"}).role == "worker"
    with pytest.raises(SettingsError, match="JWKS_URL"):
        load_settings({**worker, "EURUS_PLATFORM_OIDC_ISSUER": "https://i"})


def test_numbers_are_checked():
    with pytest.raises(SettingsError, match="from 1 to 200"):
        load_settings({**PROD, "EURUS_AI_DB_POOL_MAX": "0"})
    with pytest.raises(SettingsError, match="whole number"):
        load_settings({**PROD, "EURUS_AI_SHUTDOWN_GRACE_MS": "2.5"})
    assert load_settings({**PROD, "EURUS_AI_DB_POOL_MAX": "7"}).db.pool_max == 7


def test_the_worker_must_be_told_where_the_uploaded_files_are():
    from eurus_ai.chassis.settings import SettingsError, load_settings

    base = {
        "EURUS_PLATFORM_ENVIRONMENT": "prod",
        "EURUS_PLATFORM_POSTGRES_URL": "postgresql://app@db:5432/eurus",
        "EURUS_AI_ROLE": "worker",
    }
    with pytest.raises(SettingsError, match="EURUS_PLATFORM_OBJECT_DIR"):
        load_settings(base)
    assert load_settings({**base, "EURUS_PLATFORM_OBJECT_DIR": "/data/objects"}).object_dir == "/data/objects"
    assert load_settings({**base, "EURUS_DEV_DEFAULTS": "1", "EURUS_PLATFORM_ENVIRONMENT": "dev"}).object_dir
