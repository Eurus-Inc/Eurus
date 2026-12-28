"""Retrieval's settings, read once at start-up and checked strictly (step 8 design, section 17; decision 0018).

Time (one deadline for the whole search, section 15)
EURUS_RETRIEVAL_TIMEOUT_MS              the whole search when the caller gives no shorter deadline (MBD §6.13: 4,000)
EURUS_RETRIEVAL_EMBED_TIMEOUT_MS        at most this much of it for embedding the question (1,500)
EURUS_RETRIEVAL_STATEMENT_TIMEOUT_MS    at most this much for the search statement (2,000)
EURUS_RETRIEVAL_SCOPE_TIMEOUT_MS        at most this much for reading which datasets are searchable (500)
Candidates and fusion (MBD §10.5, §10.11)
EURUS_RETRIEVAL_CANDIDATES_PER_CHANNEL  best chunks kept from each channel (50)
EURUS_RETRIEVAL_RRF_K                   the k of reciprocal rank fusion, 1 / (k + rank) (60)
EURUS_RETRIEVAL_TOP_K                   chunks returned when the request does not say (8)
EURUS_RETRIEVAL_POOL_FACTOR             fusion keeps topK x this many candidates for scoring (2, D-8w)
EURUS_RETRIEVAL_MIN_RELEVANCE           the score floor when an embedding space has none of its own (0.4)
EURUS_RETRIEVAL_MAX_PER_DOCUMENT        the soft cap of chunks per document (4, D-8k)
EURUS_RETRIEVAL_LEXICAL_RELAX_BELOW     run the relaxed "any word" pass when the strict pass finds fewer (10)
The vector index (MBD §10.5.1, §20.5.3)
EURUS_RETRIEVAL_EXACT_MAX_CHUNKS        exact search up to this many visible chunks, the HNSW index above (20,000;
                                        0 forces the index, for tests)
EURUS_RETRIEVAL_HNSW_EF_SEARCH          how wide the index search looks (100)
EURUS_RETRIEVAL_HNSW_ITERATIVE_SCAN     keep scanning the index until enough rows pass the filters (relaxed_order)
EURUS_RETRIEVAL_HNSW_MAX_SCAN_TUPLES    ... but never past this many rows (20,000)
The query log (MBD §6.13)
EURUS_RETRIEVAL_QUERY_LOG_RETENTION_DAYS  rows older than this are deleted by the sweep (30)
EURUS_RETRIEVAL_QUERY_LOG_WRITE_TIMEOUT_MS  the longest one query log write may take (200); it runs after the answer
EURUS_RETRIEVAL_QUERY_LOG_SWEEP_INTERVAL_S  how often the retention sweep runs (86,400: daily)
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass

from eurus_ai.chassis.settings import SettingsError

ITERATIVE_SCAN_MODES = ("off", "strict_order", "relaxed_order")


@dataclass(frozen=True, slots=True)
class RetrievalSettings:
    timeout_ms: int = 4000
    embed_timeout_ms: int = 1500
    statement_timeout_ms: int = 2000
    scope_timeout_ms: int = 500
    candidates_per_channel: int = 50
    rrf_k: int = 60
    top_k: int = 8
    pool_factor: int = 2
    min_relevance: float = 0.4
    max_per_document: int = 4
    lexical_relax_below: int = 10
    exact_max_chunks: int = 20_000
    hnsw_ef_search: int = 100
    hnsw_iterative_scan: str = "relaxed_order"
    hnsw_max_scan_tuples: int = 20_000
    query_log_retention_days: int = 30
    query_log_write_timeout_ms: int = 200
    query_log_sweep_interval_s: int = 86_400


def load_retrieval_settings(env: Mapping[str, str] | None = None) -> RetrievalSettings:
    env = os.environ if env is None else env
    problems: list[str] = []
    defaults = RetrievalSettings()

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

    scan = env.get("EURUS_RETRIEVAL_HNSW_ITERATIVE_SCAN") or defaults.hnsw_iterative_scan
    if scan not in ITERATIVE_SCAN_MODES:
        problems.append(f"EURUS_RETRIEVAL_HNSW_ITERATIVE_SCAN must be one of {', '.join(ITERATIVE_SCAN_MODES)}")
        scan = defaults.hnsw_iterative_scan

    s = RetrievalSettings(
        timeout_ms=integer("EURUS_RETRIEVAL_TIMEOUT_MS", defaults.timeout_ms, 200, 30_000),
        embed_timeout_ms=integer("EURUS_RETRIEVAL_EMBED_TIMEOUT_MS", defaults.embed_timeout_ms, 100, 10_000),
        statement_timeout_ms=integer(
            "EURUS_RETRIEVAL_STATEMENT_TIMEOUT_MS", defaults.statement_timeout_ms, 100, 30_000
        ),
        scope_timeout_ms=integer("EURUS_RETRIEVAL_SCOPE_TIMEOUT_MS", defaults.scope_timeout_ms, 50, 10_000),
        candidates_per_channel=integer(
            "EURUS_RETRIEVAL_CANDIDATES_PER_CHANNEL", defaults.candidates_per_channel, 10, 200
        ),
        rrf_k=integer("EURUS_RETRIEVAL_RRF_K", defaults.rrf_k, 1, 200),
        top_k=integer("EURUS_RETRIEVAL_TOP_K", defaults.top_k, 1, 32),
        pool_factor=integer("EURUS_RETRIEVAL_POOL_FACTOR", defaults.pool_factor, 1, 8),
        min_relevance=share("EURUS_RETRIEVAL_MIN_RELEVANCE", defaults.min_relevance),
        max_per_document=integer("EURUS_RETRIEVAL_MAX_PER_DOCUMENT", defaults.max_per_document, 1, 32),
        lexical_relax_below=integer("EURUS_RETRIEVAL_LEXICAL_RELAX_BELOW", defaults.lexical_relax_below, 0, 50),
        exact_max_chunks=integer("EURUS_RETRIEVAL_EXACT_MAX_CHUNKS", defaults.exact_max_chunks, 0, 200_000),
        hnsw_ef_search=integer("EURUS_RETRIEVAL_HNSW_EF_SEARCH", defaults.hnsw_ef_search, 40, 400),
        hnsw_iterative_scan=scan,
        hnsw_max_scan_tuples=integer(
            "EURUS_RETRIEVAL_HNSW_MAX_SCAN_TUPLES", defaults.hnsw_max_scan_tuples, 1_000, 1_000_000
        ),
        query_log_retention_days=integer(
            "EURUS_RETRIEVAL_QUERY_LOG_RETENTION_DAYS", defaults.query_log_retention_days, 1, 365
        ),
        query_log_write_timeout_ms=integer(
            "EURUS_RETRIEVAL_QUERY_LOG_WRITE_TIMEOUT_MS", defaults.query_log_write_timeout_ms, 20, 5_000
        ),
        query_log_sweep_interval_s=integer(
            "EURUS_RETRIEVAL_QUERY_LOG_SWEEP_INTERVAL_S", defaults.query_log_sweep_interval_s, 60, 604_800
        ),
    )
    if problems:
        raise SettingsError("Invalid retrieval configuration:\n  - " + "\n  - ".join(problems))
    return s
