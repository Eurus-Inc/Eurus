// Database migrations: the scripts that create tables.
//
// Two kinds of tables exist:
//   - Platform tables live in the shared `platform` schema (for example the list of organisations).
//   - Tenant tables are created once per customer, inside that customer's own schema.
//
// Each module owns its tables and registers its own tenant migrations. This file only runs them, with these
// safety nets (review items M7 and S1; decisions D-1j and D-1l):
//   - A module may register its list only once, with unique, positive whole-number versions.
//   - Each applied script's checksum is stored. If an already-applied script is later edited, start-up refuses:
//     the database no longer matches what the code says it ran. Rows applied before checksums existed are backfilled.
//   - If a tenant has a version the code does not know (the database is NEWER than the code, for example after a
//     rollback to an older release), start-up refuses for that tenant instead of running old code on a new schema.
//   - Each tenant has its own lock, so one slow tenant does not block every other tenant.
//   - At start-up a tenant that fails to migrate is recorded and skipped; the rest still start (D-1l). Requests for
//     that tenant get 503 until it is fixed (see auth.ts).

import { Inject, Injectable, Logger } from '@nestjs/common';
import { createHash } from 'node:crypto';
import { Db, Tx } from './db';
import { isValidOrgKey } from './tenant-context';

export interface Migration {
  /** Order of the script within its module. A script with a higher number runs after a lower one. */
  version: number;
  sql: string;
}

/** Tenant migrations per module, filled in by each module when it loads. */
const registry = new Map<string, readonly Migration[]>();

/** Checks a list and returns a sorted, frozen copy. Throws on anything that would make the order ambiguous. */
function checkedList(module: string, migrations: Migration[]): readonly Migration[] {
  const seen = new Set<number>();
  for (const m of migrations) {
    if (!Number.isInteger(m.version) || m.version < 1) throw new Error(`migrations of "${module}": version ${m.version} must be a whole number of 1 or more`);
    if (seen.has(m.version)) throw new Error(`migrations of "${module}": version ${m.version} appears twice`);
    seen.add(m.version);
  }
  return Object.freeze([...migrations].sort((a, b) => a.version - b.version));
}

/**
 * Called once by a module to say "these are my tenant tables". Registering the same module twice is a mistake (two
 * lists, one silently wins), so it throws.
 */
export function registerTenantMigrations(module: string, migrations: Migration[]): void {
  if (registry.has(module)) throw new Error(`tenant migrations for "${module}" are already registered`);
  registry.set(module, checkedList(module, migrations));
}

/** FOR TESTS ONLY: replaces (or, with an empty list, removes) a module's migrations, to simulate a new release. */
export function replaceTenantMigrationsForTests(module: string, migrations: Migration[]): void {
  if (migrations.length) registry.set(module, checkedList(module, migrations));
  else registry.delete(module);
}

/** Every registered migration, for checks such as the migration lint. */
export function registeredTenantMigrations(): ReadonlyMap<string, readonly Migration[]> {
  return registry;
}

/** SHA-256 of a script's exact text. Any edit to an applied script, even a space, changes it. */
export const checksumOf = (sql: string) => createHash('sha256').update(sql).digest('hex');

// Platform tables are shared by all tenants. Each module adds its own tables here in its own step.
const PLATFORM_SQL = `
CREATE SCHEMA IF NOT EXISTS platform;

-- Owned by the tenant module: one row per customer organisation.
CREATE TABLE IF NOT EXISTS platform.orgs (
  org_id     uuid PRIMARY KEY,
  org_key    text NOT NULL UNIQUE CHECK (org_key ~ '^[a-z0-9]{3,32}$'),
  name       text NOT NULL,
  status     text NOT NULL DEFAULT 'active',
  created_at timestamptz NOT NULL DEFAULT now()
);

-- The outbox: events are written here in the same transaction as the change they describe, so a change and its
-- announcement either both happen or neither does. Consumers read from it (see outbox.ts).
CREATE TABLE IF NOT EXISTS platform.outbox (
  id         uuid PRIMARY KEY,
  org_key    text NOT NULL,
  type       text NOT NULL,
  subject    text NOT NULL,
  data       jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_outbox_type_created ON platform.outbox (type, created_at);

-- One row per (consumer, event) that has been handled, so no consumer handles an event twice.
CREATE TABLE IF NOT EXISTS platform.inbox (
  consumer     text NOT NULL,
  event_id     uuid NOT NULL,
  processed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (consumer, event_id)
);

-- Failed attempts per (consumer, event). After too many, the event is dead-lettered: marked handled in the inbox,
-- with the reason kept here for a human to look at.
CREATE TABLE IF NOT EXISTS platform.outbox_failures (
  consumer   text NOT NULL,
  event_id   uuid NOT NULL,
  attempts   int  NOT NULL DEFAULT 1,
  last_error text,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (consumer, event_id)
);
-- inbox and outbox_failures above are the first version of delivery tracking. They are no longer written; their rows
-- are copied into outbox_deliveries below. They are kept (not dropped) on purpose: dropping is a destructive change
-- that waits until every running copy of the app uses outbox_deliveries (expand, then contract later).

-- Every consumer and the event types it reads, so retention knows when all of them have applied an event.
CREATE TABLE IF NOT EXISTS platform.outbox_consumers (
  name       text PRIMARY KEY,
  types      text[] NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- One row per (consumer, event): the delivery state machine described in outbox.ts and contracts/events/README.md.
CREATE TABLE IF NOT EXISTS platform.outbox_deliveries (
  consumer     text NOT NULL,
  event_id     uuid NOT NULL,
  state        text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'applied', 'parked')),
  attempts     int  NOT NULL DEFAULT 0,
  available_at timestamptz NOT NULL DEFAULT now(),
  last_error   text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  applied_at   timestamptz,
  PRIMARY KEY (consumer, event_id)
);
-- The claim query reads only pending rows, oldest first; this partial index serves exactly that.
CREATE INDEX IF NOT EXISTS ix_outbox_deliveries_claim ON platform.outbox_deliveries (consumer, available_at, event_id) WHERE state = 'pending';

-- The lease path for long handlers (decision 0015, D-5d; contracts/events/README.md "Long handlers"). A leased delivery
-- is a pending row with a future available_at and a claim token; only the token's holder may apply or fail it.
-- Nullable and unused by the one-transaction path, so older code keeps working.
-- ALTER TABLE takes the strongest table lock even when the column already exists, and this text runs at every start,
-- so the ALTER runs only while a column is still missing: a normal start never queues the outbox behind it.
DO $$
BEGIN
  IF (SELECT count(*) FROM information_schema.columns
       WHERE table_schema = 'platform' AND table_name = 'outbox_deliveries'
         AND column_name IN ('claim_token', 'claimed_by', 'claimed_at')) < 3 THEN
    ALTER TABLE platform.outbox_deliveries
      ADD COLUMN IF NOT EXISTS claim_token uuid,
      ADD COLUMN IF NOT EXISTS claimed_by  text,
      ADD COLUMN IF NOT EXISTS claimed_at  timestamptz;
  END IF;
END $$;

-- Carry the first version's records over (runs every start; ON CONFLICT makes it a no-op after the first time).
-- Dead-lettered events become 'parked', the rest 'applied'.
INSERT INTO platform.outbox_deliveries (consumer, event_id, state, attempts, last_error)
  SELECT consumer, event_id, 'parked', attempts, last_error FROM platform.outbox_failures WHERE attempts >= 5
  ON CONFLICT DO NOTHING;
INSERT INTO platform.outbox_deliveries (consumer, event_id, state, applied_at)
  SELECT consumer, event_id, 'applied', processed_at FROM platform.inbox
  ON CONFLICT DO NOTHING;
`;

/** Fixed numbers for PostgreSQL advisory locks (named locks for our own use). Arbitrary, but must never change. */
const PLATFORM_LOCK = 7340001;
/** First half of the per-tenant lock key; the second half is a hash of the org key. */
const TENANT_LOCK_SPACE = 7340002;

@Injectable()
export class Migrator {
  private readonly log = new Logger('Migrator');
  /** Tenants that failed to migrate at start-up, with the reason. Requests for them get 503 (D-1l). */
  private readonly failed = new Map<string, string>();

  constructor(@Inject(Db) private readonly db: Db) {}

  /**
   * Creates the platform tables if they are missing. Safe to call many times, and from two processes at once:
   * the advisory lock makes them take turns instead of colliding.
   */
  async ensurePlatform(): Promise<void> {
    await this.db.transaction(async (tx) => {
      // Migrations may legitimately run longer than the normal per-statement limit (D-1k): switch it off here only.
      await tx.query('SET LOCAL statement_timeout = 0');
      // Waiting for another process's migration (the advisory lock) or for a busy table is normal here: allow 30 s,
      // not the 3 s that requests get (decision 0015, D-5m).
      await tx.query("SET LOCAL lock_timeout = '30s'");
      // The lock is released automatically when the transaction ends.
      await tx.query('SELECT pg_advisory_xact_lock($1)', [PLATFORM_LOCK]);
      await tx.query(PLATFORM_SQL);
    });
  }

  /**
   * Brings one tenant up to date: creates its schema if needed, then runs every module's migrations
   * that have not run yet. Call it inside a transaction, so a failure leaves nothing half-built.
   */
  async ensureTenant(tx: Tx, orgKey: string): Promise<void> {
    // The key is written into the SQL as a schema name (it cannot be a query parameter), so it must be plain.
    if (!isValidOrgKey(orgKey)) throw new Error('invalid tenant');
    await tx.query('SET LOCAL statement_timeout = 0');
    await tx.query("SET LOCAL lock_timeout = '30s'");
    // One lock per tenant (S1): two tenants migrate in parallel; two processes migrating the SAME tenant take turns.
    await tx.query('SELECT pg_advisory_xact_lock($1, hashtext($2))', [TENANT_LOCK_SPACE, orgKey]);
    const schema = `"t_${orgKey}"`;
    await tx.query(`CREATE SCHEMA IF NOT EXISTS ${schema}`);
    // This table records which migrations already ran for this tenant, so running again changes nothing.
    await tx.query(
      `CREATE TABLE IF NOT EXISTS ${schema}._migrations (
         module text NOT NULL, version int NOT NULL, applied_at timestamptz NOT NULL DEFAULT now(),
         PRIMARY KEY (module, version))`,
    );
    // Added after step 1 first shipped; tenants created before that get the column here (D-1j).
    await tx.query(`ALTER TABLE ${schema}._migrations ADD COLUMN IF NOT EXISTS checksum text`);

    const { rows } = await tx.query<{ module: string; version: number; checksum: string | null }>(
      `SELECT module, version, checksum FROM ${schema}._migrations`,
    );
    const applied = new Map(rows.map((r) => [`${r.module}:${r.version}`, r]));

    for (const [module, migrations] of registry) {
      // A version the code does not know means the schema is newer than this release: refuse rather than guess.
      const known = migrations.length ? migrations[migrations.length - 1].version : 0;
      const newest = Math.max(0, ...rows.filter((r) => r.module === module).map((r) => r.version));
      if (newest > known) {
        throw new Error(`tenant ${orgKey}: module "${module}" is at version ${newest} but this code only knows up to ${known}`);
      }

      for (const m of migrations) {
        const sum = checksumOf(m.sql);
        const done = applied.get(`${module}:${m.version}`);
        if (done) {
          if (done.checksum === null) {
            // Applied before checksums existed: trust it once and record what the code says now.
            await tx.query(`UPDATE ${schema}._migrations SET checksum = $3 WHERE module = $1 AND version = $2`, [module, m.version, sum]);
          } else if (done.checksum !== sum) {
            throw new Error(`tenant ${orgKey}: migration "${module}" v${m.version} was changed after it was applied; add a new version instead`);
          }
          continue;
        }
        // Point the script at this tenant's schema, so "CREATE TABLE datasets" creates it in the right place.
        await tx.query(`SET LOCAL search_path TO ${schema}, platform, public`);
        await tx.query(m.sql);
        await tx.query(`INSERT INTO ${schema}._migrations (module, version, checksum) VALUES ($1, $2, $3)`, [module, m.version, sum]);
      }
    }
  }

  /**
   * Start-up: brings every tenant up to date, one transaction each. A tenant that fails is logged, remembered and
   * skipped, so one broken tenant cannot keep the whole control plane from starting (D-1l).
   */
  async migrateAllTenants(): Promise<{ checked: number; failed: number }> {
    const { rows } = await this.db.platformQuery<{ org_key: string }>('SELECT org_key FROM platform.orgs ORDER BY org_key');
    for (const r of rows) {
      try {
        await this.db.transaction((tx) => this.ensureTenant(tx, r.org_key));
        this.failed.delete(r.org_key);
      } catch (err) {
        const reason = (err as Error).message;
        this.failed.set(r.org_key, reason);
        this.log.error(`tenant ${r.org_key} could not be migrated and is unavailable until fixed: ${reason}`);
      }
    }
    return { checked: rows.length, failed: this.failed.size };
  }

  /** True if this tenant failed to migrate at start-up. Its requests must not run on a half-migrated schema. */
  isUnavailable(orgKey: string): boolean {
    return this.failed.has(orgKey);
  }

  /** Tenants that failed at start-up, with the reason. Shown only in the authenticated readiness details. */
  failures(): Record<string, string> {
    return Object.fromEntries(this.failed);
  }
}
