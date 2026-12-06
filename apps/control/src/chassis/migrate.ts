// Database migrations: the scripts that create tables.
//
// Two kinds of tables exist:
//   - Platform tables live in the shared `platform` schema (for example the list of organisations).
//   - Tenant tables are created once per customer, inside that customer's own schema.
//
// Each module owns its tables and registers its own tenant migrations. This file only runs them.

import { Inject, Injectable } from '@nestjs/common';
import { Db, Tx } from './db';
import { isValidOrgKey } from './tenant-context';

export interface Migration {
  /** Order of the script within its module. A script with a higher number runs after a lower one. */
  version: number;
  sql: string;
}

/** Tenant migrations per module, filled in by each module when it loads. */
const registry = new Map<string, Migration[]>();

/** Called by a module to say "these are my tenant tables". Registering the same module again replaces its list. */
export function registerTenantMigrations(module: string, migrations: Migration[]): void {
  registry.set(module, migrations);
}
 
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
`;

@Injectable()
export class Migrator {
  constructor(@Inject(Db) private readonly db: Db) {}

  /**
   * Creates the platform tables if they are missing. Safe to call many times, and from two processes at once:
   * the advisory lock makes them take turns instead of colliding.
   */
  async ensurePlatform(): Promise<void> {
    await this.db.transaction(async (tx) => {
      // The lock is released automatically when the transaction ends. The number is arbitrary but fixed.
      await tx.query('SELECT pg_advisory_xact_lock(7340001)');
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
    await tx.query('SELECT pg_advisory_xact_lock(7340002)');
    await tx.query(`CREATE SCHEMA IF NOT EXISTS "t_${orgKey}"`);
    // This table records which migrations already ran for this tenant, so running again changes nothing.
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
        // Point the script at this tenant's schema, so "CREATE TABLE datasets" creates it in the right place.
        await tx.query(`SET LOCAL search_path TO "t_${orgKey}", platform, public`);
        await tx.query(m.sql);
        await tx.query(`INSERT INTO "t_${orgKey}"._migrations (module, version) VALUES ($1, $2)`, [module, m.version]);
      }
    }
  }
}