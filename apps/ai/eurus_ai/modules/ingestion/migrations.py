from eurus_ai.chassis.tenant_schema import Migration, register_tenant_migrations

register_tenant_migrations(
    "ingestion",
    [
        Migration(
            1,
            """
CREATE TABLE chunks (
  chunk_id        uuid PRIMARY KEY,
  dataset_id      uuid NOT NULL,
  document_id     uuid NOT NULL,
  content_version int  NOT NULL,
  seq             int  NOT NULL,
  title           text NOT NULL,
  heading         text NOT NULL,
  section_path    text[] NOT NULL DEFAULT '{}',
  content         text NOT NULL CHECK (length(content) <= 100000),
  content_tokens  int  NOT NULL,
  page_from       int,
  page_to         int,
  tsv             tsvector GENERATED ALWAYS AS (
                    setweight(to_tsvector('simple', coalesce(heading, '')), 'A') ||
                    setweight(to_tsvector('simple', content), 'B')) STORED,
  content_hash    text NOT NULL,
  created_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (document_id, content_version, seq)
);
CREATE INDEX ix_chunks_tsv ON chunks USING gin (tsv);
CREATE INDEX ix_chunks_dataset ON chunks (dataset_id, document_id);
CREATE TABLE chunk_embeddings (
  chunk_id        uuid PRIMARY KEY REFERENCES chunks (chunk_id) ON DELETE CASCADE,
  embedding_model text NOT NULL,
  embedding       vector NOT NULL,
  created_at      timestamptz NOT NULL DEFAULT now()
);""",
        )
    ],
)
