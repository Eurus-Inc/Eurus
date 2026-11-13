import { Inject, Injectable } from '@nestjs/common';
import { Db, Tx } from './db';

export interface Migration {
  version: number;
  sql: string;
}

/** Tenant migrations registered by each module when it is loaded. Provisioning runs all of them. */
const registry = new Map<string, Migration[]>();

export function registerTenantMigrations(module: string, migrations: Migration[]): void {
  registry.set(module, migrations);
}

const PLATFORM_SQL = `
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
`;

@Injectable()
export class Migrator {
  constructor(@Inject(Db) private readonly db: Db) {}

  /** Creates the platform tables if missing. Safe to run from both apps at once. */
  async ensurePlatform(): Promise<void> {
    await this.db.transaction(async (tx) => {
      await tx.query('SELECT pg_advisory_xact_lock(7340001)');
      await tx.query(PLATFORM_SQL);
    });
  }

  /** Creates the tenant schema (if missing) and applies every module's pending migrations. */
  async ensureTenant(tx: Tx, orgKey: string): Promise<void> {
    await tx.query('SELECT pg_advisory_xact_lock(7340002)');
    await tx.query(`CREATE SCHEMA IF NOT EXISTS "t_${orgKey}"`);
    await tx.query(
      `CREATE TABLE IF NOT EXISTS "t_${orgKey}"._migrations (
         module text NOT NULL, version int NOT NULL, applied_at timestamptz NOT NULL DEFAULT now(),
         PRIMARY KEY (module, version))`,
    );
    for (const [module, migrations] of registry) {
      for (const m of [...migrations].sort((a, b) => a.version - b.version)) {
        const done = await tx.query(
          `SELECT 1 FROM "t_${orgKey}"._migrations WHERE module = $1 AND version = $2`,
          [module, m.version],
        );
        if (done.rowCount) continue;
        await tx.query(`SET LOCAL search_path TO "t_${orgKey}", platform, public`);
        await tx.query(m.sql);
        await tx.query(`INSERT INTO "t_${orgKey}"._migrations (module, version) VALUES ($1, $2)`, [module, m.version]);
      }
    }
  }
}
