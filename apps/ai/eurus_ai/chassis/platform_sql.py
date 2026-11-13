"""Platform tables shared with the control plane. Owned by the control plane's chassis; created here too with
IF NOT EXISTS so either app can start first. tools/platform-sql.test.mjs fails if the two copies drift apart."""

PLATFORM_SQL = """
CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS platform;
CREATE TABLE IF NOT EXISTS platform.orgs (
  org_id     uuid PRIMARY KEY,
  org_key    text NOT NULL UNIQUE CHECK (org_key ~ '^[a-z0-9]{3,32}$'),
  name       text NOT NULL,
  status     text NOT NULL DEFAULT 'active',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS platform.outbox (
  id         uuid PRIMARY KEY,
  org_key    text NOT NULL,
  type       text NOT NULL,
  subject    text NOT NULL,
  data       jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_outbox_type_created ON platform.outbox (type, created_at);
CREATE TABLE IF NOT EXISTS platform.outbox_failures (
  consumer   text NOT NULL,
  event_id   uuid NOT NULL,
  attempts   int  NOT NULL DEFAULT 1,
  last_error text,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (consumer, event_id)
);
CREATE TABLE IF NOT EXISTS platform.inbox (
  consumer     text NOT NULL,
  event_id     uuid NOT NULL,
  processed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (consumer, event_id)
);
"""
