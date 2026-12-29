"""The one table retrieval owns, in each tenant's schema (step 8 design, section 8.2; decision D-8l).

retrieval_query_logs: one row per search, so a bad search can be reproduced (step 16's evaluation) and a chat turn's
trace can say what was retrieved (step 9). It holds the QUESTION TEXT, which is Restricted data: kept 30 days (a daily
sweep deletes older rows, querylog.py) and never copied into ordinary log lines (rule R11). Nothing reads it yet
except tests; the admin reading route waits for step 16 or 17.
"""

from eurus_ai.chassis.migrate import Migration

V1 = """
CREATE TABLE retrieval_query_logs (
  query_id            uuid PRIMARY KEY,                -- UUIDv7; returned to the caller as queryId
  ts                  timestamptz NOT NULL DEFAULT now(),
  origin              text NOT NULL CHECK (origin IN ('search','chat','eval')),
  actor_sub           text,                            -- the token's subject; NULL for calls without a person
  turn_id             uuid,                            -- set by the orchestrator (step 9)
  query_text          text NOT NULL CHECK (length(query_text) <= 4000),   -- Restricted data, 30 days
  dataset_ids         uuid[] NOT NULL,
  mode                text NOT NULL CHECK (mode IN ('semantic','hybrid')),
  top_k               int  NOT NULL,
  min_relevance       real,                            -- the floor used; NULL when nothing was searched
  result_count        int  NOT NULL,
  no_context_reason   text CHECK (no_context_reason IN ('no_ready_documents','no_candidates','below_threshold')),
  error_code          text,                            -- the error code when the search failed (EUR-RET-0503, ...)
  result_chunk_ids    uuid[] NOT NULL DEFAULT '{}',    -- in final order
  result_scores       real[] NOT NULL DEFAULT '{}',
  degraded            text[] NOT NULL DEFAULT '{}',    -- for example 'space_unavailable:<embeddingSpaceId>'
  diagnostics         jsonb NOT NULL DEFAULT '{}',     -- counts, timings, the form used (never text)
  total_ms            int  NOT NULL
);
CREATE INDEX ix_rql_ts ON retrieval_query_logs (ts);
"""

MIGRATIONS = [Migration(1, V1)]
