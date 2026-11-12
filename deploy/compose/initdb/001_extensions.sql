-- Runs once, when the local PostgreSQL volume is first created.
CREATE EXTENSION IF NOT EXISTS vector;
-- Platform-wide tables (organizations, outbox, audit) live here; each tenant gets its own schema t_<orgKey>.
CREATE SCHEMA IF NOT EXISTS platform;
