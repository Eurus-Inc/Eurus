// Database access for the control plane.
//
// Every customer ("tenant") has its own PostgreSQL schema named t_<orgKey>. This file is where a request
// is pinned to one of them, so a query written as "SELECT * FROM datasets" can only ever see the
// datasets of the tenant the request belongs to.

import { Inject, Injectable, OnModuleDestroy } from '@nestjs/common';
import { Pool, PoolClient } from 'pg';
import { CONFIG, Config } from './config';
import { isValidOrgKey, TenantContext } from './tenant-context';

/** A database connection inside a transaction. When created by withTenant, it can only see that tenant's tables. */
export type Tx = PoolClient;

@Injectable()
export class Db implements OnModuleDestroy {
  /** Connections are reused between requests. The pool opens them on demand, up to 10 at a time. */
  readonly pool: Pool;

  constructor(@Inject(CONFIG) config: Config) {
    this.pool = new Pool({ connectionString: config.postgresUrl, max: 10 });
    // A connection that is sitting unused can still fail (for example when PostgreSQL restarts).
    // The pool reports that as an 'error' event, and Node exits if nothing is listening for it.
    // Logging it is enough: the pool discards the broken connection and opens a new one when needed.
    this.pool.on('error', (err) => console.error('idle database connection failed:', err.message));
  }

  /** Closes all connections. Called by Nest on shutdown. */
  async onModuleDestroy(): Promise<void> {
    await this.pool.end();
  }
   
  /**
   * Runs `fn` inside a transaction that is pinned to the tenant's schema.
   * This is the only way module code should reach tenant tables.
   */
  async withTenant<T>(ctx: TenantContext, fn: (tx: Tx) => Promise<T>): Promise<T> {
    // A schema name cannot be sent as a query parameter, so it is written into the SQL text below.
    // That is only safe because the key is first checked to be 3-32 lowercase letters or digits.
    if (!isValidOrgKey(ctx.orgKey)) throw new Error('invalid tenant');
    return this.transaction(async (tx) => {
      // SET LOCAL lasts only until the transaction ends, so the setting cannot leak to the next request
      // that happens to reuse this connection. `platform` and `public` stay visible for shared tables.
      await tx.query(`SET LOCAL search_path TO "t_${ctx.orgKey}", platform, public`);
      return fn(tx);
    });
  }

  /** Runs `fn` in a transaction that is not tied to a tenant. Use it for platform tables only. */
  async transaction<T>(fn: (tx: Tx) => Promise<T>): Promise<T> {
    const client = await this.pool.connect();
    try {
      await client.query('BEGIN');
      const result = await fn(client);
      await client.query('COMMIT');
      return result;
    } catch (err) {
      // Undo everything `fn` did. If the rollback itself fails, report the original error, not this one.
      await client.query('ROLLBACK').catch(() => undefined);
      throw err;
    } finally {
      // Always hand the connection back, or the pool would run out after a few failures.
      client.release();
    }
  }
}
