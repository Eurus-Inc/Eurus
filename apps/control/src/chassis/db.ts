import { Inject, Injectable, OnModuleDestroy } from '@nestjs/common';
import { Pool, PoolClient } from 'pg';
import { CONFIG, Config } from './config';
import { isValidOrgKey, TenantContext } from './tenant-context';

/** A transaction client whose search_path is the tenant schema. Tables of other tenants are unreachable. */
export type Tx = PoolClient;

@Injectable()
export class Db implements OnModuleDestroy {
  readonly pool: Pool;

  constructor(@Inject(CONFIG) config: Config) {
    this.pool = new Pool({ connectionString: config.postgresUrl, max: 10 });
  }

  async onModuleDestroy(): Promise<void> {
    await this.pool.end();
  }

  /** Runs fn in a transaction scoped to the tenant's schema. */
  async withTenant<T>(ctx: TenantContext, fn: (tx: Tx) => Promise<T>): Promise<T> {
    if (!isValidOrgKey(ctx.orgKey)) throw new Error('invalid tenant');
    return this.transaction(async (tx) => {
      // orgKey is validated against ^[a-z0-9]{3,32}$ above, so it is safe to inline as an identifier.
      await tx.query(`SET LOCAL search_path TO "t_${ctx.orgKey}", platform, public`);
      return fn(tx);
    });
  }

  /** Runs fn in a transaction with no tenant schema (platform tables only). */
  async transaction<T>(fn: (tx: Tx) => Promise<T>): Promise<T> {
    const client = await this.pool.connect();
    try {
      await client.query('BEGIN');
      const result = await fn(client);
      await client.query('COMMIT');
      return result;
    } catch (err) {
      await client.query('ROLLBACK').catch(() => undefined);
      throw err;
    } finally {
      client.release();
    }
  }
}
