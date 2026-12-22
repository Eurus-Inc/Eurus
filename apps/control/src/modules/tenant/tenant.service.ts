// Organisations: creating one (with its own database schema) and reading the caller's own.

import { Inject, Injectable } from '@nestjs/common';
import { Db } from '../../chassis/db';
import { uuid7 } from '../../chassis/ids';
import { Migrator } from '../../chassis/migrate';
import { invalid, notFound, Problem } from '../../chassis/problem';
import { isValidOrgKey, TenantContext } from '../../chassis/tenant-context';
import { OrgRow, TenantRepository } from './tenant.repository';

/** The organisation as clients see it (camelCase), matching `Organization` in contracts/openapi/control.yaml. */
export interface Organization {
  orgId: string;
  orgKey: string;
  name: string;
  status: string;
  createdAt: string;
}

const toOrg = (r: OrgRow): Organization => ({
  orgId: r.org_id,
  orgKey: r.org_key,
  name: r.name,
  status: r.status,
  createdAt: r.created_at.toISOString(),
});

/**
 * Org keys that may not be used (decision D-2m). The key becomes part of schema, graph, storage and cache names
 * (t_<key>, eurus:<key>:...) and appears in logs and URLs of tools, so words that look like system names would be
 * confusing or dangerous there.
 */
export const RESERVED_ORG_KEYS: ReadonlySet<string> = new Set([
  'platform', 'public', 'admin', 'administrator', 'system', 'root', 'api', 'internal', 'eurus', 'default',
  'postgres', 'pgcatalog', 'information', 'null', 'undefined', 'test', 'tenant', 'tenants', 'support', 'security',
]);

/** Makes an org key from a name: lower-case letters and digits only, at most 32 characters. */
export function deriveOrgKey(name: string): string {
  return name.toLowerCase().replace(/[^a-z0-9]/g, '').slice(0, 32);
}

@Injectable()
export class TenantService {
  constructor(
    @Inject(Db) private readonly db: Db,
    @Inject(Migrator) private readonly migrator: Migrator,
    @Inject(TenantRepository) private readonly repo: TenantRepository,
  ) {}

  /**
   * Creates the organisation and its tenant schema in ONE transaction. If any step fails, the database
   * keeps neither the row nor the schema, so there is never a half-created customer.
   */
  async create(name: string, requestedKey?: string): Promise<Organization> {
    const orgKey = requestedKey ?? deriveOrgKey(name);
    if (!isValidOrgKey(orgKey)) {
      throw invalid('orgKey must be 3 to 32 lower-case letters or digits', [
        {
          // Point at the field the caller can fix: their own key, or the name we could not turn into one.
          pointer: requestedKey ? '/orgKey' : '/name',
          code: 'pattern',
          message: 'Cannot derive a valid orgKey; pass one explicitly',
        },
      ]);
    }
    if (RESERVED_ORG_KEYS.has(orgKey)) {
      throw invalid(`orgKey "${orgKey}" is reserved`, [
        { pointer: requestedKey ? '/orgKey' : '/name', code: 'reserved', message: 'This key is reserved; choose another' },
      ]);
    }
    try {
      return await this.db.transaction(async (tx) => {
        const row = await this.repo.insert(tx, uuid7(), orgKey, name);
        await this.migrator.ensureTenant(tx, orgKey);
        return toOrg(row);
      });
    } catch (err) {
      // 23505 is PostgreSQL's "unique violation": the key is taken. Letting the database decide avoids a race
      // between "check if free" and "insert" when two requests arrive together.
      if ((err as { code?: string }).code === '23505') {
        throw new Problem(409, 'EUR-ORG-0409', `orgKey "${orgKey}" is already in use`);
      }
      throw err;
    }
  }

  /** The caller's own organisation, and only that one. */
  async current(ctx: TenantContext): Promise<Organization> {
    const row = await this.repo.findCurrent(ctx);
    if (!row) throw notFound('EUR-API-0404', 'Organization');
    return toOrg(row);
  }
}
