import { registerTenantMigrations } from '../../chassis/migrate';

registerTenantMigrations('conversation', [
  {
    version: 1,
    sql: `
CREATE TABLE conversations (
  conversation_id uuid PRIMARY KEY,
  owner_id        text NOT NULL,
  title           text,
  dataset_ids     uuid[] NOT NULL,
  status          text NOT NULL DEFAULT 'active',
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_conversations_owner ON conversations (owner_id, created_at DESC, conversation_id DESC);
CREATE TABLE messages (
  message_id      uuid PRIMARY KEY,
  conversation_id uuid NOT NULL REFERENCES conversations (conversation_id) ON DELETE CASCADE,
  seq             int  NOT NULL,
  role            text NOT NULL CHECK (role IN ('user','assistant')),
  content         text NOT NULL,
  citations       jsonb NOT NULL DEFAULT '[]'::jsonb,
  answer_meta     jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (conversation_id, seq)
);`,
  },
]);
