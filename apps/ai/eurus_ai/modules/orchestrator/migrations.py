"""The one table the orchestrator owns so far, in each tenant's schema (decision 0020).

chat_deliveries: the delivery ledger for replies on messaging channels. One row per part of a reply, written BEFORE the
send, so a crash between "the answer is ready" and "the platform took it" never loses a reply silently:
  pending     recorded, never sent: after a restart, sent plainly
  attempting  the send was in flight: after a restart, the platform MAY have it, so it is sent again with a short
              "this may be a duplicate" note (an honest at-least-once)
  delivered   the platform confirmed it; the text is cleared at once (it is the customer's answer: Restricted data)
  failed      refused once; retried after a back-off, up to EURUS_ORCHESTRATOR_DELIVERY_MAX_ATTEMPTS
  abandoned   given up (a refusal that can never succeed, too many attempts, or too old); the text is cleared
Delivered and abandoned rows are deleted after EURUS_ORCHESTRATOR_DELIVERY_RETENTION_DAYS. `turn_id` points at the
turn trace once it exists (piece 9.1); there is no foreign key yet.
"""

from eurus_ai.chassis.migrate import Migration

V1 = """
CREATE TABLE chat_deliveries (
  delivery_id          uuid PRIMARY KEY,                -- UUIDv7
  turn_id              uuid NOT NULL,
  channel              text NOT NULL CHECK (length(channel) BETWEEN 1 AND 32),
  account_id           text NOT NULL CHECK (length(account_id) BETWEEN 1 AND 256),
  chat_id              text NOT NULL CHECK (length(chat_id) BETWEEN 1 AND 256),   -- personal data (a phone number)
  reply_to             text CHECK (length(reply_to) <= 256),
  part_index           int  NOT NULL CHECK (part_index >= 1),
  part_count           int  NOT NULL CHECK (part_count >= part_index),
  content              text NOT NULL CHECK (length(content) <= 64000),          -- '' once delivered or abandoned
  status               text NOT NULL CHECK (status IN ('pending','attempting','delivered','failed','abandoned')),
  attempts             int  NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  last_error           text CHECK (last_error IN
                         ('too_long','bad_format','forbidden','not_found','rate_limited','transient','unknown','stale')),
  retry_not_before     timestamptz,
  platform_message_id  text CHECK (length(platform_message_id) <= 256),
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  UNIQUE (turn_id, part_index)
);
CREATE INDEX ix_cd_open ON chat_deliveries (channel, account_id, created_at)
  WHERE status IN ('pending','attempting','failed');
CREATE INDEX ix_cd_closed ON chat_deliveries (updated_at) WHERE status IN ('delivered','abandoned');
"""

MIGRATIONS = [Migration(1, V1)]
