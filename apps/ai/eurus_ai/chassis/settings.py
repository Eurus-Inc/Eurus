from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Process settings. Environment variables are named EURUS_AI_<KEY>."""

    model_config = SettingsConfigDict(env_prefix="EURUS_AI_", extra="ignore")

    role: Literal["api", "worker"] = "api"
    port: int = 8090


@lru_cache
def get_settings() -> Settings:
    return Settings()
