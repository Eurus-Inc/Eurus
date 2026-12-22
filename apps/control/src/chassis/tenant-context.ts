/**
 * The tenant a request acts for. It is created only by the auth layer from the
 * validated token claim `eurus.tid`, never from a header, query or body value.
 * Repositories take a TenantContext, never a raw orgKey string.
 */
export interface TenantContext {
  readonly orgKey: string;
  readonly orgId: string;
  readonly userId: string;
  readonly roles: readonly Role[];
}

export const ROLES = [
  'PlatformAdmin',
  'OrgAdmin',
  'Admin',
  'DatasetAdmin',
  'User',
  'ExternalUser',
  'Builder',
  'LiveAgent',
  'Auditor',
] as const;

export type Role = (typeof ROLES)[number];

const ORG_KEY = /^[a-z0-9]{3,32}$/;

export function isValidOrgKey(value: string): boolean {
  return ORG_KEY.test(value);
}

/**
 * A TenantContext for a BACKGROUND JOB that works on one tenant at a time (decision 0012): the job reads the tenant's
 * key and id from platform.orgs, never from an event or a request. The user id names the job, so its writes are
 * traceable, and it has no roles, so it can never pass a permission check meant for people.
 * Never call this from request-handling code: requests get their TenantContext only from the token.
 */
export function tenantContextForJob(orgKey: string, orgId: string, job: string): TenantContext {
  if (!isValidOrgKey(orgKey)) throw new Error('invalid tenant');
  return { orgKey, orgId, userId: `system:${job}`, roles: [] };
}

/** Names of the per-tenant resources, as fixed by the Build Guide §1.5. */
export function tenantResourceNames(orgKey: string) {
  if (!isValidOrgKey(orgKey)) {
    throw new Error(`invalid orgKey: ${orgKey}`);
  }
  return {
    postgresSchema: `t_${orgKey}`,
    neo4jTenantId: orgKey,
    objectPrefix: `t-${orgKey}`,
    redisPrefix: `eurus:${orgKey}:`,
  };
}
