// Tables the conversation module creates inside every tenant's own schema.
//
// The shape, in one picture:
//   conversations 1--* turns 1--* messages 1--* message_feedback
//   conversations 1--* turn_requests            (one row per turn request, so a retried request is not applied twice)
//   conversation_settings                       (one row per tenant: delete window, retention, question limit)
//
// A TURN is one question and its answers. An answer can be tried up to 3 times (variants). Editing a question makes
// a new turn next to the old one (same parent); the old one is kept and stays viewable (rule R14).
//
// The database itself enforces the rules that must never break, so a bug in the code cannot break them:
//   - order numbers are unique per conversation (R3);
//   - at most one answer per conversation is being written at a time: `messages_one_active` IS the turn lock (R9);
//   - a lease exists exactly while an answer is being written (R10);
//   - every text, list and JSON field has a size limit (R7).
import { registerTenantMigrations } from '../../chassis/migrate';

registerTenantMigrations('conversation', [
  {
    version: 1,
    sql: `
CREATE TABLE conversations (
  id                    uuid PRIMARY KEY,                     -- chosen by the caller (UUIDv7), so a create can be retried
  owner_id              text NOT NULL,                        -- the token's subject; every query filters on it (R4)
  title                 text CHECK (char_length(title) <= 120),
  title_source          text NOT NULL DEFAULT 'auto' CHECK (title_source IN ('auto', 'user')),
  status                text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed', 'deleted')),
  mode                  text NOT NULL DEFAULT 'standard' CHECK (mode IN ('standard', 'quick', 'playground')),
  dataset_ids           uuid[] NOT NULL DEFAULT '{}' CHECK (cardinality(dataset_ids) <= 20),
  last_seq              int NOT NULL DEFAULT 0,               -- last message number handed out (R3)
  last_turn_no          int NOT NULL DEFAULT 0,               -- last turn number handed out (R3); also the turn cap
  question_count        int NOT NULL DEFAULT 0,               -- questions asked, edits included (ADR-355)
  session_number        int NOT NULL DEFAULT 0,               -- ADR-355 (decision D-4r)
  session_started_at    timestamptz,
  last_user_message_at  timestamptz,
  last_activity_at      timestamptz NOT NULL DEFAULT now(),   -- only moves forward; list order and retention
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  deleted_at            timestamptz,
  purge_at              timestamptz,                          -- when a deleted conversation is removed for good
  CHECK ((status = 'deleted') = (deleted_at IS NOT NULL AND purge_at IS NOT NULL))
);
-- The list: own conversations, newest activity first. Partial, so deleted rows never slow it down.
CREATE INDEX conversations_list ON conversations (owner_id, last_activity_at DESC, id DESC) WHERE status <> 'deleted';
-- The purge job: deleted rows by removal time.
CREATE INDEX conversations_purge ON conversations (purge_at) WHERE status = 'deleted';
-- The retention job: live rows by age.
CREATE INDEX conversations_retention ON conversations (last_activity_at) WHERE status <> 'deleted';

CREATE TABLE turns (
  id                   uuid PRIMARY KEY,                       -- chosen by the orchestrator
  conversation_id      uuid NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
  turn_no              int NOT NULL,
  parent_turn_id       uuid REFERENCES turns (id) ON DELETE CASCADE,  -- the turn this one follows (R12)
  edited_from_turn_id  uuid REFERENCES turns (id) ON DELETE CASCADE,  -- set when this turn is an edit of another
  version_no           smallint NOT NULL DEFAULT 1 CHECK (version_no >= 1), -- 1 = original question, 2.. = edits
  superseded_at        timestamptz,                            -- set when an edit replaced it; the rows stay (R14)
  session_number       int NOT NULL,
  question_number      int NOT NULL,
  created_at           timestamptz NOT NULL DEFAULT now(),
  UNIQUE (conversation_id, turn_no)
);
CREATE INDEX turns_parent ON turns (parent_turn_id);
-- Also used by the cascade when a conversation is purged (each deleted turn looks up the turns edited from it).
CREATE INDEX turns_edited_from ON turns (edited_from_turn_id);
-- The versions of one question are the turns that share a parent, numbered once each. NULLS NOT DISTINCT makes this
-- hold for the first question too, whose parent is NULL.
CREATE UNIQUE INDEX turns_version ON turns (conversation_id, parent_turn_id, version_no) NULLS NOT DISTINCT;

CREATE TABLE messages (
  id                    uuid PRIMARY KEY,                      -- chosen by the orchestrator, so a retry is recognised
  conversation_id       uuid NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
  turn_id               uuid NOT NULL REFERENCES turns (id) ON DELETE CASCADE,
  seq                   int NOT NULL,
  role                  text NOT NULL CHECK (role IN ('user', 'assistant')),
  status                text NOT NULL CHECK (status IN ('received', 'streaming', 'completed', 'failed', 'cancelled', 'blocked', 'retracted')),
  text                  text NOT NULL DEFAULT '',
  format                text NOT NULL DEFAULT 'markdown' CHECK (format IN ('markdown', 'plain')),
  answer_status         text CHECK (answer_status IN ('answered', 'no_answer', 'clarify', 'refused', 'handoff', 'action', 'unavailable')),
  finish_reason         text CHECK (finish_reason IN ('stop', 'length', 'no_answer', 'cancelled', 'error', 'lease_expired', 'blocked', 'retracted')),
  error_code            text CHECK (error_code ~ '^EUR-[A-Z]+-[0-9]{4}$'),
  citations             jsonb NOT NULL DEFAULT '[]',
  answer_meta           jsonb,                                 -- model class, usage, latency; never prompts (R8)
  variant_index         smallint,
  selected              boolean NOT NULL DEFAULT false,        -- the variant shown by default and used as history
  exclude_from_context  boolean NOT NULL DEFAULT false,        -- left out of what the model sees later
  content_hash          text,                                  -- SHA-256 of the finalized content, to spot a retried finalize
  lease_expires_at      timestamptz,
  cancel_requested_at   timestamptz,
  created_at            timestamptz NOT NULL DEFAULT now(),
  finished_at           timestamptz,
  UNIQUE (conversation_id, seq),
  CHECK (role = 'assistant' OR char_length(text) <= 32000),
  CHECK (role = 'user' OR char_length(text) <= 64000),
  CHECK (jsonb_typeof(citations) = 'array' AND jsonb_array_length(citations) <= 50),
  CHECK (answer_meta IS NULL OR (jsonb_typeof(answer_meta) = 'object' AND pg_column_size(answer_meta) <= 65536)),
  CHECK ((role = 'user' AND variant_index IS NULL) OR (role = 'assistant' AND variant_index BETWEEN 1 AND 3)),
  CHECK ((status = 'streaming') = (lease_expires_at IS NOT NULL))
);
-- R9: at most one answer per conversation is being written. This index is the turn lock.
CREATE UNIQUE INDEX messages_one_active ON messages (conversation_id) WHERE status = 'streaming';
-- Variants inside a turn are numbered once; a turn has exactly one question.
CREATE UNIQUE INDEX messages_variant ON messages (turn_id, variant_index) WHERE role = 'assistant';
CREATE UNIQUE INDEX messages_one_question ON messages (turn_id) WHERE role = 'user';
-- One answer shown per turn: two selected variants would both appear in the history and in the model's context.
CREATE UNIQUE INDEX messages_one_selected ON messages (turn_id) WHERE selected;
-- All messages of a turn: history, edit, the versions view, and the cascade when a conversation is purged.
CREATE INDEX messages_turn ON messages (turn_id);
-- The lease sweeper looks only at answers being written.
CREATE INDEX messages_leases ON messages (lease_expires_at) WHERE status = 'streaming';

CREATE TABLE turn_requests (
  owner_id              text NOT NULL,
  client_request_id     uuid NOT NULL,                         -- the MBD's clientTurnId
  request_hash          text NOT NULL,                         -- SHA-256 of the normalised request
  kind                  text NOT NULL CHECK (kind IN ('ask', 'regenerate', 'edit')),
  -- Checked at commit, not at once: a request that creates its conversation claims its id BEFORE that row exists.
  conversation_id       uuid NOT NULL REFERENCES conversations (id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  turn_id               uuid NOT NULL,
  user_message_id       uuid,                                  -- NULL for regenerate
  assistant_message_id  uuid NOT NULL,
  created_at            timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (owner_id, client_request_id)
);
CREATE INDEX turn_requests_conversation ON turn_requests (conversation_id);

CREATE TABLE message_feedback (
  message_id   uuid NOT NULL REFERENCES messages (id) ON DELETE CASCADE,
  user_id      text NOT NULL,
  value        text NOT NULL CHECK (value IN ('up', 'down')),
  reason_code  text CHECK (reason_code IN ('inaccurate', 'incomplete', 'not_relevant', 'outdated', 'wrong_citation', 'harmful', 'other')),
  comment      text CHECK (char_length(comment) <= 2000),
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (message_id, user_id)
);

CREATE TABLE conversation_settings (
  id                      boolean PRIMARY KEY DEFAULT true CHECK (id),  -- forces a single row
  delete_window           text NOT NULL DEFAULT '30d' CHECK (delete_window IN ('24h', '7d', '30d', '90d')),
  retention_days          int NOT NULL DEFAULT 90 CHECK (retention_days BETWEEN 1 AND 3650),
  max_user_message_chars  int NOT NULL DEFAULT 4000 CHECK (max_user_message_chars BETWEEN 100 AND 32000),
  updated_by              text,
  updated_at              timestamptz NOT NULL DEFAULT now()
);`,
  },
]);
