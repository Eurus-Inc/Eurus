"""The gateway's settings, read once at start-up and checked strictly, like the chassis settings (rule R8).

EURUS_MODEL_GATEWAY_TEST_ADAPTERS       "1" enables the offline `local` provider (MBD §12.4.3's switch name).
                                        Refused with EURUS_PLATFORM_ENVIRONMENT=prod or civic, even if set (rule G10).
EURUS_MODEL_GATEWAY_TIMEOUTS            JSON overrides per purpose group, for example
                                        {"answer.*": {"firstTokenMs": 20000, "idleMs": 30000, "totalMs": 180000}}
EURUS_MODEL_GATEWAY_LOCAL_DIMS          size of `local` embeddings (default 1536, production's embed.default size)
EURUS_MODEL_GATEWAY_LOCAL_CHUNK_WORDS   words per `local` stream chunk (default 1)
EURUS_MODEL_GATEWAY_LOCAL_DELAY_MS      pause between `local` chunks (default 0)
EURUS_MODEL_GATEWAY_CLASSES             optional comma list: only these classes get routes (tests of "no route")
"""

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass

from eurus_ai.chassis.settings import SettingsError

from .types import ModelClass

# The offline local provider answers with fake text, so it is allowed ONLY in these environments. Everything else
# (prod, civic, staging, a typo, a different capital letter) is refused: a list of "bad" names can be got round by
# a name nobody thought of, a list of "good" names cannot.
LOCAL_PROVIDER_ENVIRONMENTS = frozenset({"dev", "test", "ci", "local"})


@dataclass(frozen=True, slots=True)
class GatewaySettings:
    test_adapters: bool
    timeout_overrides: dict[str, dict[str, int]]
    local_dims: int
    local_chunk_words: int
    local_delay_ms: int
    classes: frozenset[ModelClass] | None


def load_gateway_settings(env: Mapping[str, str] | None = None, environment: str | None = None) -> GatewaySettings:
    """`environment`: the platform settings' environment when the process has them (the one place it is decided)."""
    env = os.environ if env is None else env
    problems: list[str] = []
    environment = environment or env.get("EURUS_PLATFORM_ENVIRONMENT", "dev")
    test_adapters = env.get("EURUS_MODEL_GATEWAY_TEST_ADAPTERS") == "1"
    environment = environment.strip().lower()
    if test_adapters and environment not in LOCAL_PROVIDER_ENVIRONMENTS:
        problems.append(
            f"EURUS_MODEL_GATEWAY_TEST_ADAPTERS=1 is only allowed when EURUS_PLATFORM_ENVIRONMENT is one of "
            f'{", ".join(sorted(LOCAL_PROVIDER_ENVIRONMENTS))} (got "{environment}"): the '
            "offline local provider must never answer real users"
        )

    def integer(name: str, fallback: int, low: int, high: int) -> int:
        raw = env.get(name)
        if raw is None or raw == "":
            return fallback
        if not raw.isdigit() or not low <= int(raw) <= high:
            problems.append(f'{name} must be a whole number from {low} to {high} (got "{raw}")')
            return fallback
        return int(raw)

    overrides: dict[str, dict[str, int]] = {}
    raw = env.get("EURUS_MODEL_GATEWAY_TIMEOUTS")
    if raw:
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("not an object")
            for group, limits in parsed.items():
                if not isinstance(limits, dict) or not set(limits) <= {"firstTokenMs", "idleMs", "totalMs"}:
                    raise ValueError(f"bad entry for {group}")
                if not all(isinstance(v, int) and 1 <= v <= 3_600_000 for v in limits.values()):
                    raise ValueError(f"limits for {group} must be whole milliseconds")
                overrides[group] = limits
        except ValueError as err:
            problems.append(f"EURUS_MODEL_GATEWAY_TIMEOUTS is not valid JSON of purpose limits ({err})")

    classes: frozenset[ModelClass] | None = None
    if env.get("EURUS_MODEL_GATEWAY_CLASSES"):
        try:
            classes = frozenset(
                ModelClass(c.strip()) for c in env["EURUS_MODEL_GATEWAY_CLASSES"].split(",") if c.strip()
            )
        except ValueError as err:
            problems.append(f"EURUS_MODEL_GATEWAY_CLASSES has an unknown class ({err})")

    settings = GatewaySettings(
        test_adapters=test_adapters,
        timeout_overrides=overrides,
        # pgvector's HNSW index takes at most 2,000 dimensions (MBD §12.7.3).
        local_dims=integer("EURUS_MODEL_GATEWAY_LOCAL_DIMS", 1536, 8, 2000),
        local_chunk_words=integer("EURUS_MODEL_GATEWAY_LOCAL_CHUNK_WORDS", 1, 1, 1000),
        local_delay_ms=integer("EURUS_MODEL_GATEWAY_LOCAL_DELAY_MS", 0, 0, 60_000),
        classes=classes,
    )
    if problems:
        raise SettingsError("Invalid model gateway configuration:\n  - " + "\n  - ".join(problems))
    return settings
