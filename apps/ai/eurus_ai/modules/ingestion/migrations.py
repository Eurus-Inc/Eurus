"""Ingestion's tables in each tenant's schema (step 7 design, section 8; MBD §20.5.2 names where it has them).

Owned by ingestion; nothing else writes them (one owner per table). Retrieval (step 8) reads only the three views at the
end, so the rules "the active version only" and "never a deleted document" live in one place (MBD ADR-177). A later
change adds `_v2` views instead of changing these.

No org_id column and no row-level security: tenancy is the schema (step 1), and RLS on one module alone would protect
nothing.

The `vector` extension (pgvector) must exist before `halfvec` can be used. It is not a "trusted" extension, so only a
superuser can create it. In compose an init script does it, in CI the database user is the superuser. If it is missing
and this user may not create it, the migration stops with a message that says exactly that (decision D-7v), instead of
a bare "type halfvec does not exist".
"""

from eurus_ai.chassis.migrate import Migration

V1 = """
-- One lock for "create the extension", so two processes migrating two tenants at once never both try.
SELECT pg_advisory_xact_lock(7340110);
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') THEN
    BEGIN
      CREATE EXTENSION vector SCHEMA public;
    EXCEPTION WHEN insufficient_privilege THEN
      RAISE EXCEPTION USING MESSAGE =
        'the pgvector extension "vector" is not installed and this database user may not install it; '
        || 'ask a database administrator to run: CREATE EXTENSION vector SCHEMA public';
    END;
  END IF;
END $$;

-- One row per embedding model and size used by this tenant (MBD §9.9.1). A dataset is locked to one of them.
CREATE TABLE embedding_spaces (
  embedding_space_id uuid PRIMARY KEY,
  compatibility_key  text NOT NULL UNIQUE,         -- the gateway's vector space id, e.g. 'local/hash-bow@1536'
  model_class        text NOT NULL,
  dims               int  NOT NULL CHECK (dims BETWEEN 8 AND 4000),
  distance           text NOT NULL DEFAULT 'cosine' CHECK (distance IN ('cosine')),
  index_name         text NOT NULL UNIQUE,         -- the partial HNSW index of this space (created at run time)
  min_similarity     real NOT NULL CHECK (min_similarity BETWEEN 0 AND 1),   -- step 8's recall floor (A5)
  min_relevance      real NOT NULL CHECK (min_relevance BETWEEN 0 AND 1),    -- step 8's default precision floor (A5)
  status             text NOT NULL DEFAULT 'building' CHECK (status IN ('building','ready','retiring','retired')),
  created_at         timestamptz NOT NULL DEFAULT now()
);

-- The dataset's lock on one space (D-7o; it moves to the control plane's dataset settings when those exist).
CREATE TABLE dataset_embedding_spaces (
  dataset_id         uuid PRIMARY KEY,
  embedding_space_id uuid NOT NULL REFERENCES embedding_spaces (embedding_space_id),
  locked_at          timestamptz NOT NULL DEFAULT now()
);

-- One row per document: what readers may see, and the fence that stops outdated work (sections 8.2 and 9).
CREATE TABLE document_index_states (
  document_id          uuid PRIMARY KEY,
  dataset_id           uuid NOT NULL,
  title                text NOT NULL DEFAULT '',   -- from the uploaded event (A1)
  status               text NOT NULL CHECK (status IN ('indexing','indexed','partially_indexed','failed','deleted')),
  latest_attempt       int  NOT NULL,             -- the newest control-plane attempt seen (the fence)
  last_index_version   int  NOT NULL DEFAULT 0,   -- each attempt takes the next number
  active_index_version int,                       -- what readers see; NULL means nothing
  content_version      int  NOT NULL DEFAULT 1,
  embedding_space_id   uuid REFERENCES embedding_spaces (embedding_space_id),
  chunk_count          int  NOT NULL DEFAULT 0,   -- of the ACTIVE version
  token_count          int  NOT NULL DEFAULT 0,
  page_count           int,
  warning_count        int  NOT NULL DEFAULT 0,
  input_sha256         text,
  parser_version       text,
  chunker_version      text,
  settings_hash        text,
  error_code           text,
  indexed_at           timestamptz,
  deleted_at           timestamptz,
  updated_at           timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_dis_dataset ON document_index_states (dataset_id, status);

-- One row per attempt (section 8.3).
CREATE TABLE ingestion_jobs (
  job_id        uuid PRIMARY KEY,
  document_id   uuid NOT NULL,
  dataset_id    uuid NOT NULL,
  attempt       int  NOT NULL,
  index_version int  NOT NULL,
  trigger       text NOT NULL DEFAULT 'upload' CHECK (trigger IN ('upload')),
  status        text NOT NULL CHECK (status IN ('running','succeeded','partially_succeeded','failed','superseded',
                                                'cancelled')),
  stage         text CHECK (stage IN ('fetching','parsing','chunking','embedding','indexing')),
  progress      int  NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
  runs          int  NOT NULL DEFAULT 1,          -- deliveries of this attempt that started (a crash, a lost lease)
  parse_crashes int  NOT NULL DEFAULT 0,          -- a second crash or timeout of the parser fails the document
  chunk_count   int,
  steps         jsonb NOT NULL DEFAULT '[]',      -- [{name, startedAt, endedAt, metrics}]
  error_code    text,
  worker        text,
  started_at    timestamptz NOT NULL DEFAULT now(),
  ended_at      timestamptz,
  UNIQUE (document_id, attempt)
);
CREATE INDEX ix_jobs_document ON ingestion_jobs (document_id, started_at DESC);

-- What happened to a document, in fixed messages: never document content (MBD §9.10, rule I12).
CREATE TABLE document_processing_log (
  log_id        uuid PRIMARY KEY,
  document_id   uuid NOT NULL,
  index_version int,
  job_id        uuid,
  ts            timestamptz NOT NULL DEFAULT now(),
  step          text NOT NULL CHECK (step IN ('fetch','parse','chunk','embed','index','delete')),
  level         text NOT NULL CHECK (level IN ('info','warn','error')),
  code          text NOT NULL,
  message       text NOT NULL CHECK (length(message) <= 500),
  details       jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX ix_dpl_document ON document_processing_log (document_id, ts DESC);

-- The chunks (MBD §20.5.2 plus the §9 locator columns).
CREATE TABLE chunks (
  chunk_id              uuid PRIMARY KEY,         -- uuid5 of (document_id, index_version, seq): a redelivery rewrites
  dataset_id            uuid NOT NULL,
  document_id           uuid NOT NULL,
  index_version         int  NOT NULL,
  content_version       int  NOT NULL,
  seq                   int  NOT NULL,
  kind                  text NOT NULL CHECK (kind IN ('text','table','code')),
  heading               text NOT NULL DEFAULT '',
  content               text NOT NULL CHECK (length(content) <= 100000),
  content_tokens        int  NOT NULL,
  section_path          text[] NOT NULL DEFAULT '{}',
  section_id            text,
  page_from             int,
  page_to               int,
  page_offsets          int[],
  char_start            int,
  char_end              int,
  overlap_prefix_tokens int  NOT NULL DEFAULT 0,
  language              text,
  fts_config            regconfig NOT NULL DEFAULT 'simple',
  tsv                   tsvector GENERATED ALWAYS AS (
                          setweight(to_tsvector(fts_config, heading), 'A') ||
                          setweight(to_tsvector(fts_config, content), 'B')) STORED,
  content_hash          text NOT NULL,            -- sha256 of what was embedded (heading + content)
  metadata              jsonb NOT NULL DEFAULT '{}',
  created_at            timestamptz NOT NULL DEFAULT now(),
  UNIQUE (document_id, index_version, seq)
);
CREATE INDEX ix_chunk_tsv ON chunks USING gin (tsv);
CREATE INDEX ix_chunk_dataset ON chunks (dataset_id, document_id, index_version);
CREATE INDEX ix_chunk_hash ON chunks (content_hash);

-- Vectors, one per chunk and space. The column has no fixed size: the size belongs to the space (MBD ADR-457).
CREATE TABLE chunk_embeddings (
  chunk_id           uuid NOT NULL REFERENCES chunks (chunk_id) ON DELETE CASCADE,
  embedding_space_id uuid NOT NULL REFERENCES embedding_spaces (embedding_space_id),
  dataset_id         uuid NOT NULL,
  embedding          halfvec NOT NULL,
  created_at         timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (chunk_id, embedding_space_id)
);
CREATE INDEX ix_ce_space_dataset ON chunk_embeddings (embedding_space_id, dataset_id);

-- What retrieval reads (step 8 design, section 8.1). The active-version POINTER decides visibility (A7): during a
-- re-index the status is 'indexing' but the previous version stays searchable until the switch.
CREATE VIEW v_retrieval_chunks_v1 AS
SELECT c.chunk_id, c.dataset_id, c.document_id, c.index_version, c.content_version, c.seq, c.kind,
       s.title, c.heading, c.content, c.section_path, c.section_id, c.page_from, c.page_to, c.page_offsets,
       c.char_start, c.char_end, c.language, c.fts_config, c.tsv, s.embedding_space_id
FROM   chunks c
JOIN   document_index_states s
  ON   s.document_id = c.document_id
 AND   s.active_index_version = c.index_version
WHERE  s.status <> 'deleted';

CREATE VIEW v_retrieval_vectors_v1 AS
SELECT e.chunk_id, e.embedding_space_id, e.dataset_id, e.embedding
FROM   chunk_embeddings e;

CREATE VIEW v_retrieval_datasets_v1 AS
SELECT l.dataset_id, sp.embedding_space_id, sp.compatibility_key, sp.model_class, sp.dims,
       sp.min_similarity, sp.min_relevance,
       -- 'chunk_embeddings'::regclass is fixed when the view is created (this tenant's table), so the answer does not
       -- depend on the reader's search path.
       (sp.status = 'ready' AND EXISTS (
           SELECT 1 FROM pg_index i JOIN pg_class ix ON ix.oid = i.indexrelid
           WHERE  i.indrelid = 'chunk_embeddings'::regclass AND ix.relname = sp.index_name
             AND  i.indisvalid AND i.indisready)) AS ann_ready,
       count(st.document_id) FILTER (WHERE st.active_index_version IS NOT NULL AND st.status <> 'deleted')
                                                                            AS visible_documents,
       coalesce(sum(st.chunk_count) FILTER (WHERE st.active_index_version IS NOT NULL AND st.status <> 'deleted'), 0)
                                                                            AS visible_chunks,
       count(st.document_id) FILTER (WHERE st.status = 'indexing')          AS indexing_documents
FROM   dataset_embedding_spaces l
JOIN   embedding_spaces sp USING (embedding_space_id)
LEFT JOIN document_index_states st ON st.dataset_id = l.dataset_id
GROUP  BY l.dataset_id, sp.embedding_space_id;
"""

# Version 2 (step 8, N1): the chunk view also shows how many characters at the start of a chunk repeat the end of the
# previous one (`overlap_chars`, kept in `chunks.metadata` since step 7). Step 9 merges neighbouring chunks into one
# source and must drop that repeated text. The column is added at the END: CREATE OR REPLACE VIEW may only append
# columns, so every reader of the existing columns is unaffected. Chunks written without the value count as 0.
V2 = """
CREATE OR REPLACE VIEW v_retrieval_chunks_v1 AS
SELECT c.chunk_id, c.dataset_id, c.document_id, c.index_version, c.content_version, c.seq, c.kind,
       s.title, c.heading, c.content, c.section_path, c.section_id, c.page_from, c.page_to, c.page_offsets,
       c.char_start, c.char_end, c.language, c.fts_config, c.tsv, s.embedding_space_id,
       coalesce((c.metadata->>'overlapChars')::int, 0) AS overlap_chars
FROM   chunks c
JOIN   document_index_states s
  ON   s.document_id = c.document_id
 AND   s.active_index_version = c.index_version
WHERE  s.status <> 'deleted';
"""

MIGRATIONS = [Migration(1, V1), Migration(2, V2)]
