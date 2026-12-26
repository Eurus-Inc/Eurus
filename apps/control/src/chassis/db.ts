// Database access for the control plane.
//
// Every customer ("tenant") has its own PostgreSQL schema named t_<orgKey>. This file is where a request
// is pinned to one of them, so a query written as "SELECT * FROM datasets" can only ever see the
// datasets of the tenant the request belongs to.
//
// The connection pool is private (decision D-1e). Code outside this file reaches the database in only three ways:
//   - withTenant(ctx, fn): a transaction pinned to one tenant's schema. The only way to reach tenant tables.
//   - transaction(fn):     a transaction NOT tied to a tenant, for platform tables and migrations.
//   - platformQuery(...):  one statement on platform tables, outside any transaction.
// A lint rule (tools/check-boundaries.mjs) fails the build if any other file touches the pool or imports `pg`.

import { Inject, Injectable, Logger, OnApplicationShutdown } from '@nestjs/common';
import { Pool, PoolClient, QueryResult, QueryResultRow } from 'pg';
import { CONFIG, Config } from './config';
import { isValidOrgKey, TenantContext } from './tenant-context';

/** A database connection inside a transaction. When created by withTenant, it can only see that tenant's tables. */
export type Tx = PoolClient;

/** How busy the pool is. `waiting` counts callers queued for a free connection. */
export interface PoolStats {
  total: number;
  idle: number;
  waiting: number;
}

@Injectable()
export class Db implements OnApplicationShutdown {
  private readonly log = new Logger('Db');
  /** Connections are reused between requests. The pool opens them on demand, up to config.db.poolMax at a time. */
  private readonly pool: Pool;
  private closed = false;

  constructor(@Inject(CONFIG) config: Config) {
    this.pool = new Pool({
      connectionString: config.postgresUrl,
      max: config.db.poolMax,
      // Give up waiting for a connection instead of hanging the request forever when the database is unreachable.
      connectionTimeoutMillis: config.db.connectTimeoutMs,
      // Close connections that have been idle for 30 s, so a quiet app does not hold connections it does not need.
      idleTimeoutMillis: 30_000,
      // These two are sent to PostgreSQL as session settings on every new connection (decision D-1k):
      // a runaway statement is cancelled, and a transaction left open (a bug, or a crashed request) is ended.
      statement_timeout: config.db.statementTimeoutMs,
      idle_in_transaction_session_timeout: config.db.idleInTransactionTimeoutMs,
      // A statement never waits longer than this behind someone else's lock (decision 0015, D-5m); see problem.filter.ts
      // for the 503 the caller gets.
      lock_timeout: config.db.lockTimeoutMs,
      // Shown in pg_stat_activity, so an operator can tell this app's connections from everyone else's.
      application_name: 'eurus-control',
    });
    // A connection that is sitting unused can still fail (for example when PostgreSQL restarts).
    // The pool reports that as an 'error' event, and Node exits if nothing is listening for it.
    // Logging it is enough: the pool discards the broken connection and opens a new one when needed.
    this.pool.on('error', (err) => this.log.error(`idle database connection failed: ${err.message}`));
  }

  /**
   * Closes all connections. Nest calls this LAST during shutdown, after the web server has stopped and in-flight
   * requests have finished (decision D-1h). Closing in onModuleDestroy instead (as step 1 first did) cut the database
   * away from requests that were still running.
   */
  async onApplicationShutdown(): Promise<void> {
    await this.close();
  }

  /** Closes the pool once; calling it again does nothing. Tests that create their own Db call this. */
  async close(): Promise<void> {
    if (this.closed) return;
    this.closed = true;
    try {
      await this.pool.end();
    } catch (err) {
      // A failure here must not stop the rest of the shutdown.
      this.log.error(`closing the database pool failed: ${(err as Error).message}`);
    }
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

  /** Runs `fn` in a transaction that is not tied to a tenant. Use it for platform tables and migrations only. */
  async transaction<T>(fn: (tx: Tx) => Promise<T>): Promise<T> {
    const client = await this.pool.connect();
    // While a connection is checked out, the pool does not listen for its errors. If PostgreSQL ends it (for example
    // the idle-in-transaction limit fired, or the server restarted), the 'error' event would crash the whole process.
    // Listen, remember it, and throw this connection away instead of returning it to the pool.
    let broken: Error | undefined;
    const onError = (err: Error) => {
      broken = err;
      this.log.warn(`database connection ended during a transaction: ${err.message}`);
    };
    client.on('error', onError);
    try {
      await client.query('BEGIN');
      const result = await fn(client);
      await client.query('COMMIT');
      return result;
    } catch (err) {
      // Undo everything `fn` did. If the rollback itself fails, report the original error, not this one.
      if (!broken) await client.query('ROLLBACK').catch(() => undefined);
      throw err;
    } finally {
      client.off('error', onError);
      // Always hand the connection back, or the pool would run out after a few failures. A broken one is destroyed.
      client.release(broken);
    }
  }

  /**
   * One statement on PLATFORM tables (schema `platform`), outside any transaction. Never use it for tenant tables:
   * it does not pin a tenant schema, so an unqualified table name would resolve to the wrong place.
   */
  async platformQuery<R extends QueryResultRow = QueryResultRow>(sql: string, params: unknown[] = []): Promise<QueryResult<R>> {
    return this.pool.query<R>(sql, params);
  }

  /**
   * Runs `fn` only if no other process holds the same job lock, and returns its result; returns undefined (without
   * running `fn`) if someone else holds it. Used so a background job (retention, sweepers) runs on one replica at a
   * time. The lock is a SESSION advisory lock on a connection that sits outside any transaction, so the
   * idle-in-transaction limit cannot cut it off while `fn` works on other connections. If this process dies,
   * PostgreSQL releases the lock with the connection.
   */
  async withSessionLock<T>(key: number, fn: () => Promise<T>): Promise<T | undefined> {
    const client = await this.pool.connect();
    let locked = false;
    try {
      const { rows } = await client.query('SELECT pg_try_advisory_lock($1) AS ok', [key]);
      locked = rows[0].ok === true;
      if (!locked) return undefined;
      return await fn();
    } finally {
      if (locked) await client.query('SELECT pg_advisory_unlock($1)', [key]).catch(() => undefined);
      client.release();
    }
  }

  /** "Is the database answering?" for readiness. Throws when it is not. */
  async ping(): Promise<void> {
    await this.pool.query('SELECT 1');
  }

  /** Current pool usage, for readiness (saturation) and the readiness details. */
  stats(): PoolStats {
    return { total: this.pool.totalCount, idle: this.pool.idleCount, waiting: this.pool.waitingCount };
  }
}
