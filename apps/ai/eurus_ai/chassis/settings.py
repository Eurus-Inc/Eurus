from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings of this app. Environment variables are named EURUS_AI_<KEY>."""

    model_config = SettingsConfigDict(env_prefix="EURUS_AI_", extra="ignore")

    role: Literal["api", "worker"] = "api"
    port: int = 8090
    control_url: str = "http://localhost:8080"
    outbox_poll_ms: int = 1000


class PlatformSettings(BaseSettings):
    """Settings shared with the control plane. Environment variables are named EURUS_PLATFORM_<KEY>."""

    model_config = SettingsConfigDict(env_prefix="EURUS_PLATFORM_", extra="ignore")

    postgres_url: str = "postgresql://eurus:eurus@localhost:5432/eurus"
    oidc_issuer: str = "http://localhost:8081/realms/eurus-dev"
    audience: str = "eurus-api"
    oidc_jwks_url: str | None = None
    jwt_public_key: str | None = None
    jwt_public_key_file: str | None = None
    object_dir: str = ".data/objects"

    def public_key_pem(self) -> str | None:
        if self.jwt_public_key:
            return self.jwt_public_key
        if self.jwt_public_key_file:
            with open(self.jwt_public_key_file, encoding="utf-8") as f:
                return f.read()
        return None


@lru_cache
def get_settings() -> Settings:
    return Settings()


def get_platform_settings() -> PlatformSettings:
    # Not cached: tests set the environment first.
    return PlatformSettings()
