// Tables the dataset module creates inside every tenant's own schema.
import { registerTenantMigrations } from '../../chassis/migrate';

registerTenantMigrations('dataset', [
  {
    version: 1,
    sql: `
CREATE TABLE datasets (
  dataset_id  uuid PRIMARY KEY,
  name        text NOT NULL,
  description text,
  status      text NOT NULL DEFAULT 'active',
  created_by  text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE documents (
  document_id     uuid PRIMARY KEY,
  dataset_id      uuid NOT NULL REFERENCES datasets (dataset_id),
  title           text NOT NULL,
  media_type      text NOT NULL,
  size_bytes      bigint NOT NULL,
  checksum_sha256 text NOT NULL,
  object_key      text NOT NULL,
  content_version int NOT NULL DEFAULT 1,
  status          text NOT NULL CHECK (status IN ('indexing','indexed','partially_indexed','failed')),
  chunk_count     int NOT NULL DEFAULT 0,
  error_code      text,
  created_by      text NOT NULL,
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  -- The same bytes in one dataset are one document. The database enforces it, so two requests racing cannot both win.
  UNIQUE (dataset_id, checksum_sha256)
);
CREATE INDEX ix_documents_dataset ON documents (dataset_id, created_at DESC, document_id DESC);`,
  },
  {
    // Which indexing attempt is current (decision D-3i). Every retry increments it, and a result is applied only if it
    // names the current attempt, so a late answer from an earlier attempt can never overwrite a newer one.
    version: 2,
    sql: `ALTER TABLE documents ADD COLUMN IF NOT EXISTS attempt int NOT NULL DEFAULT 1;`,
  },
]);
