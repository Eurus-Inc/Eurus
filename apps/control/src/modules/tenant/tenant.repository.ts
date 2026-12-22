// All SQL for the tenant module's own table, platform.orgs. Nothing else touches this table.

import { Inject, Injectable } from '@nestjs/common';
import { Db, Tx } from '../../chassis/db';
import { TenantContext } from '../../chassis/tenant-context';

export interface OrgRow {
  org_id: string;
  org_key: string;
  name: string;
  status: string;
  created_at: Date;
}

@Injectable()
export class TenantRepository {
  constructor(@Inject(Db) private readonly db: Db) {}

  /** Adds the organisation. Runs inside the caller's transaction so it can be undone with the schema. */
  async insert(tx: Tx, orgId: string, orgKey: string, name: string): Promise<OrgRow> {
    const { rows } = await tx.query<OrgRow>(
      'INSERT INTO platform.orgs (org_id, org_key, name) VALUES ($1, $2, $3) RETURNING *',
      [orgId, orgKey, name],
    );
    return rows[0];
  }

  /** The caller's own organisation. The key comes from the checked token (the TenantContext), never from the request. */
  async findCurrent(ctx: TenantContext): Promise<OrgRow | undefined> {
    const { rows } = await this.db.platformQuery<OrgRow>('SELECT * FROM platform.orgs WHERE org_key = $1', [ctx.orgKey]);
    return rows[0];
  }
}
