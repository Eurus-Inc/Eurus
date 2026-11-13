import { Inject, Injectable } from '@nestjs/common';
import { Db } from '../../chassis/db';
import { uuid7 } from '../../chassis/ids';
import { Migrator } from '../../chassis/migrate';
import { invalid, notFound, Problem } from '../../chassis/problem';
import { isValidOrgKey, TenantContext } from '../../chassis/tenant-context';

export interface Organization {
  orgId: string;
  orgKey: string;
  name: string;
  status: string;
  createdAt: string;
}

const toOrg = (r: Record<string, any>): Organization => ({
  orgId: r.org_id,
  orgKey: r.org_key,
  name: r.name,
  status: r.status,
  createdAt: (r.created_at as Date).toISOString(),
});

/** Derives an org key from a name: lower case letters and digits only, at most 32 characters. */
export function deriveOrgKey(name: string): string {
  return name.toLowerCase().replace(/[^a-z0-9]/g, '').slice(0, 32);
}

@Injectable()
export class TenantService {
  constructor(
    @Inject(Db) private readonly db: Db,
    @Inject(Migrator) private readonly migrator: Migrator,
  ) {}

  /** Creates the organization and its tenant schema in one transaction (synchronous provisioning). */
  async create(name: string, requestedKey?: string): Promise<Organization> {
    const orgKey = requestedKey ?? deriveOrgKey(name);
    if (!isValidOrgKey(orgKey)) {
      throw invalid('orgKey must be 3 to 32 lower-case letters or digits', [
        { pointer: requestedKey ? '/orgKey' : '/name', code: 'pattern', message: 'Cannot derive a valid orgKey; pass one explicitly' },
      ]);
    }
    try {
      return await this.db.transaction(async (tx) => {
        const { rows } = await tx.query(
          'INSERT INTO platform.orgs (org_id, org_key, name) VALUES ($1, $2, $3) RETURNING *',
          [uuid7(), orgKey, name],
        );
        await this.migrator.ensureTenant(tx, orgKey);
        return toOrg(rows[0]);
      });
    } catch (err) {
      if ((err as { code?: string }).code === '23505') {
        throw new Problem(409, 'EUR-ORG-0409', `orgKey "${orgKey}" is already in use`);
      }
      throw err;
    }
  }

  async current(ctx: TenantContext): Promise<Organization> {
    const { rows } = await this.db.pool.query('SELECT * FROM platform.orgs WHERE org_key = $1', [ctx.orgKey]);
    if (!rows.length) throw notFound('EUR-API-0404', 'Organization');
    return toOrg(rows[0]);
  }
}
