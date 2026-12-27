"""Ingestion's settings, read once at start-up and checked strictly (step 7 design, section 17; decision D-7u).

Limits and timings
EURUS_INGESTION_EMBED_BATCH_SIZE            inputs per gateway call (MBD: 64)
EURUS_INGESTION_EMBED_RETRY_DELAYS_MS       waits between the 3 tries of one batch (default "2000,8000")
EURUS_INGESTION_EMBED_MAX_RETRY_AFTER_S     the longest wait a provider's Retry-After may ask for (60 s)
EURUS_INGESTION_MAX_FILE_BYTES              defence in depth; the control plane refuses larger uploads (20 MB)
EURUS_INGESTION_MAX_PAGES_PER_DOCUMENT      PDF page limit (MBD: 2,000)
EURUS_INGESTION_MAX_TEXT_CHARS              extracted-text limit (8 M characters)
EURUS_INGESTION_MAX_CHUNKS_PER_DOCUMENT     chunk limit (5,000)
EURUS_INGESTION_PARSE_CONCURRENCY_PER_POD   parse children at once (MBD: 2)
EURUS_INGESTION_PARSE_TIMEOUT_S             base wall-clock limit of a parse child (120 s; + 30 s per MB, max 600 s)
EURUS_INGESTION_PARSE_MEMORY_MB             address-space limit of a parse child, Linux only (1,536 MiB)
EURUS_INGESTION_LEASE_S                     how long a claimed upload is hidden from other workers (MBD ADR-153: 60 s)
EURUS_INGESTION_RUN_LIMIT_S                 the uploaded consumer's run limit (1,200 s); it must stay below the control
                                            plane's stuck timeout (EURUS_CONTROL_INDEXING_TIMEOUT_MINUTES, 30), or the
                                            control plane would re-announce a document that is still being worked on.
Chunking (MBD §9.7; platform defaults until dataset settings exist)
EURUS_INGESTION_CHUNK_SIZE_TOKENS           512 (128-2,048)
EURUS_INGESTION_CHUNK_OVERLAP_TOKENS        64 (0 to half the size)
EURUS_INGESTION_CHUNK_MIN_TOKENS            50 (0-256)
EURUS_INGESTION_TABLE_MAX_TOKENS            1,024 (256-4,096)
Vector index and floors (a new embedding space gets these; each space keeps its own afterwards)
EURUS_INGESTION_HNSW_M                      16 (4-64)
EURUS_INGESTION_HNSW_EF_CONSTRUCTION        128 (16-512)
EURUS_INGESTION_MIN_SIMILARITY              recall floor for real models (0.20, MBD §9.9.1)
EURUS_INGESTION_MIN_RELEVANCE               precision floor for real models (0.40, MBD ADR-237)
EURUS_INGESTION_LOCAL_MIN_SIMILARITY        the same for the offline `local` embedder (0.03)
EURUS_INGESTION_LOCAL_MIN_RELEVANCE         (0.08); its hashed vectors give much lower cosines for related texts
Housekeeping
EURUS_INGESTION_SWEEP_INTERVAL_S            how often the leftover sweep runs (3,600 s)
EURUS_INGESTION_SWEEP_LEFTOVER_AGE_S        how old a leftover version must be before it is removed (3,600 s)
EURUS_INGESTION_SWEEP_BATCH                 at most this many chunk rows removed per tenant per round (5,000)
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass

from eurus_ai.chassis.settings import SettingsError

from .chunker import ChunkSettings

MB = 1024 * 1024


@dataclass(frozen=True, slots=True)
class IngestionSettings:
    embed_batch_size: int
    embed_retry_delays_s: tuple[float, ...]
    embed_max_retry_after_s: float
    max_file_bytes: int
    max_pages: int
    max_text_chars: int
    max_chunks: int
    parse_concurrency: int
    parse_timeout_s: int
    parse_memory_mb: int
    lease_s: int
    run_limit_s: int
    chunking: ChunkSettings
    hnsw_m: int
    hnsw_ef_construction: int
    floors: tuple[float, float]
    local_floors: tuple[float, float]
    sweep_interval_s: int
    sweep_leftover_age_s: int
    sweep_batch: int

    def parse_timeout_for(self, size_bytes: int) -> float:
        """120 s plus 30 s per megabyte, at most 600 s (the size-scaled rule of D-7f)."""
        return min(600.0, self.parse_timeout_s + 30 * size_bytes / MB)

    def floors_for(self, compatibility_key: str) -> tuple[float, float]:
        """(min_similarity, min_relevance) a new embedding space starts with."""
        return self.local_floors if compatibility_key.startswith("local/") else self.floors


def load_ingestion_settings(env: Mapping[str, str] | None = None) -> IngestionSettings:
    env = os.environ if env is None else env
    problems: list[str] = []

    def integer(name: str, fallback: int, low: int, high: int) -> int:
        raw = env.get(name)
        if raw is None or raw == "":
            return fallback
        if not raw.isdigit() or not low <= int(raw) <= high:
            problems.append(f'{name} must be a whole number from {low} to {high} (got "{raw}")')
            return fallback
        return int(raw)

    def share(name: str, fallback: float) -> float:
        raw = env.get(name)
        if raw is None or raw == "":
            return fallback
        try:
            value = float(raw)
        except ValueError:
            value = -1.0
        if not 0.0 <= value <= 1.0:
            problems.append(f'{name} must be a number from 0 to 1 (got "{raw}")')
            return fallback
        return value

    delays: tuple[float, ...] = (2.0, 8.0)
    raw_delays = env.get("EURUS_INGESTION_EMBED_RETRY_DELAYS_MS")
    if raw_delays:
        parts = raw_delays.split(",")
        if len(parts) != 2 or not all(p.strip().isdigit() and int(p) <= 60_000 for p in parts):
            problems.append("EURUS_INGESTION_EMBED_RETRY_DELAYS_MS must be two whole numbers of ms, at most 60000")
        else:
            delays = tuple(int(p) / 1000 for p in parts)

    run_limit = integer("EURUS_INGESTION_RUN_LIMIT_S", 1200, 60, 3600)
    control_timeout_min = integer("EURUS_CONTROL_INDEXING_TIMEOUT_MINUTES", 30, 1, 24 * 60)
    if run_limit >= control_timeout_min * 60:
        problems.append(
            f"EURUS_INGESTION_RUN_LIMIT_S ({run_limit}) must be below the control plane's stuck timeout "
            f"({control_timeout_min} min = {control_timeout_min * 60} s)"
        )

    size = integer("EURUS_INGESTION_CHUNK_SIZE_TOKENS", 512, 128, 2048)
    chunking = ChunkSettings(
        size=size,
        overlap=integer("EURUS_INGESTION_CHUNK_OVERLAP_TOKENS", 64, 0, size // 2),
        min_tokens=integer("EURUS_INGESTION_CHUNK_MIN_TOKENS", 50, 0, 256),
        table_max=integer("EURUS_INGESTION_TABLE_MAX_TOKENS", 1024, 256, 4096),
    )

    settings = IngestionSettings(
        embed_batch_size=integer("EURUS_INGESTION_EMBED_BATCH_SIZE", 64, 1, 512),
        embed_retry_delays_s=delays,
        embed_max_retry_after_s=float(integer("EURUS_INGESTION_EMBED_MAX_RETRY_AFTER_S", 60, 1, 600)),
        max_file_bytes=integer("EURUS_INGESTION_MAX_FILE_BYTES", 20 * MB, 1, 512 * MB),
        max_pages=integer("EURUS_INGESTION_MAX_PAGES_PER_DOCUMENT", 2000, 1, 100_000),
        max_text_chars=integer("EURUS_INGESTION_MAX_TEXT_CHARS", 8_000_000, 1_000, 100_000_000),
        max_chunks=integer("EURUS_INGESTION_MAX_CHUNKS_PER_DOCUMENT", 5000, 1, 100_000),
        parse_concurrency=integer("EURUS_INGESTION_PARSE_CONCURRENCY_PER_POD", 2, 1, 32),
        parse_timeout_s=integer("EURUS_INGESTION_PARSE_TIMEOUT_S", 120, 1, 600),
        parse_memory_mb=integer("EURUS_INGESTION_PARSE_MEMORY_MB", 1536, 256, 16_384),
        lease_s=integer("EURUS_INGESTION_LEASE_S", 60, 15, 600),
        run_limit_s=run_limit,
        chunking=chunking,
        hnsw_m=integer("EURUS_INGESTION_HNSW_M", 16, 4, 64),
        hnsw_ef_construction=integer("EURUS_INGESTION_HNSW_EF_CONSTRUCTION", 128, 16, 512),
        floors=(share("EURUS_INGESTION_MIN_SIMILARITY", 0.20), share("EURUS_INGESTION_MIN_RELEVANCE", 0.40)),
        local_floors=(
            share("EURUS_INGESTION_LOCAL_MIN_SIMILARITY", 0.03),
            share("EURUS_INGESTION_LOCAL_MIN_RELEVANCE", 0.08),
        ),
        sweep_interval_s=integer("EURUS_INGESTION_SWEEP_INTERVAL_S", 3600, 60, 86_400),
        sweep_leftover_age_s=integer("EURUS_INGESTION_SWEEP_LEFTOVER_AGE_S", 3600, 600, 86_400),
        sweep_batch=integer("EURUS_INGESTION_SWEEP_BATCH", 5000, 100, 100_000),
    )
    if problems:
        raise SettingsError("Invalid ingestion configuration:\n  - " + "\n  - ".join(problems))
    return settings
