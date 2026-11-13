import {
  CanActivate,
  createParamDecorator,
  ExecutionContext,
  Inject,
  Injectable,
  SetMetadata,
} from '@nestjs/common';
import { Reflector } from '@nestjs/core';
import { createPublicKey, KeyObject } from 'node:crypto';
import { createRemoteJWKSet, jwtVerify, JWTVerifyGetKey } from 'jose';
import { CONFIG, Config } from './config';
import { Db } from './db';
import { isUuid } from './ids';
import { forbidden, Problem, unauthenticated } from './problem';
import { isValidOrgKey, ROLES, Role, TenantContext } from './tenant-context';

export interface AuthContext {
  userId: string;
  roles: readonly Role[];
  /** null for platform-only tokens (eurus.tid = "_platform"). */
  tenant: TenantContext | null;
  channel: string;
}

const PUBLIC = 'eurus:public';
const ROLES_KEY = 'eurus:roles';
export const Public = () => SetMetadata(PUBLIC, true);
/** The caller needs at least one of these roles. Routes without @Roles accept any authenticated tenant user. */
export const RolesAllowed = (...roles: Role[]) => SetMetadata(ROLES_KEY, roles);

export const Auth = createParamDecorator((_: unknown, ctx: ExecutionContext): AuthContext => {
  return ctx.switchToHttp().getRequest().auth;
});

/** The caller's tenant. The tenant comes only from the validated token, never from the request. */
export const Tenant = createParamDecorator((_: unknown, ctx: ExecutionContext): TenantContext => {
  const tenant = (ctx.switchToHttp().getRequest().auth as AuthContext | undefined)?.tenant;
  if (!tenant) throw forbidden('This route needs a tenant token');
  return tenant;
});

@Injectable()
export class AuthGuard implements CanActivate {
  private readonly keys: KeyObject | JWTVerifyGetKey | undefined;
  private readonly orgCache = new Map<string, number>();

  constructor(
    @Inject(CONFIG) private readonly config: Config,
    @Inject(Db) private readonly db: Db,
    @Inject(Reflector) private readonly reflector: Reflector,
  ) {
    if (config.jwksUrl) this.keys = createRemoteJWKSet(new URL(config.jwksUrl));
    else if (config.jwtPublicKeyPem) this.keys = createPublicKey(config.jwtPublicKeyPem);
  }

  async canActivate(context: ExecutionContext): Promise<boolean> {
    const targets = [context.getHandler(), context.getClass()];
    if (this.reflector.getAllAndOverride<boolean>(PUBLIC, targets)) return true;

    const req = context.switchToHttp().getRequest();
    const header: string | undefined = req.headers?.authorization;
    if (!header?.startsWith('Bearer ')) throw unauthenticated();
    if (!this.keys) throw new Problem(503, 'EUR-API-0503', 'No token verification key is configured');

    let payload: Record<string, unknown>;
    try {
      const options = {
        issuer: this.config.oidcIssuer,
        audience: this.config.audience,
        clockTolerance: 60,
        algorithms: ['ES256', 'RS256'],
        requiredClaims: ['exp', 'iat', 'sub'],
      };
      ({ payload } = this.keys instanceof KeyObject
        ? await jwtVerify(header.slice(7), this.keys, options)
        : await jwtVerify(header.slice(7), this.keys, options));
    } catch {
      throw unauthenticated('Token is not valid');
    }

    const auth = await this.toAuth(payload);
    req.auth = auth;

    const needed = this.reflector.getAllAndOverride<Role[]>(ROLES_KEY, targets);
    if (needed?.length && !needed.some((r) => auth.roles.includes(r))) throw forbidden('Your role does not allow this');
    return true;
  }

  private async toAuth(p: Record<string, unknown>): Promise<AuthContext> {
    const sub = p.sub;
    const tid = p['eurus.tid'];
    const oid = p['eurus.oid'];
    const rawRoles = p['eurus.roles'];
    if (typeof sub !== 'string' || typeof tid !== 'string' || !Array.isArray(rawRoles)) {
      throw unauthenticated('Token is missing required claims');
    }
    const roles = rawRoles.filter((r): r is Role => (ROLES as readonly string[]).includes(r as string));
    const channel = typeof p['eurus.ctx'] === 'string' ? (p['eurus.ctx'] as string) : 'api';

    if (tid === '_platform') {
      if (!roles.includes('PlatformAdmin')) throw unauthenticated('Platform token without PlatformAdmin');
      return { userId: sub, roles, tenant: null, channel };
    }
    if (!isValidOrgKey(tid) || !isUuid(oid)) throw unauthenticated('Token tenant claims are not valid');
    await this.assertActiveOrg(tid, oid);
    return { userId: sub, roles, tenant: { orgKey: tid, orgId: oid, userId: sub, roles }, channel };
  }

  /** The token's tenant must exist, be active, and match the org id. Cached briefly. */
  private async assertActiveOrg(orgKey: string, orgId: string): Promise<void> {
    const cacheKey = `${orgKey}:${orgId}`;
    if ((this.orgCache.get(cacheKey) ?? 0) > Date.now()) return;
    const { rowCount } = await this.db.pool.query(
      "SELECT 1 FROM platform.orgs WHERE org_key = $1 AND org_id = $2 AND status = 'active'",
      [orgKey, orgId],
    );
    if (!rowCount) throw unauthenticated('Token tenant is not active');
    this.orgCache.set(cacheKey, Date.now() + 10_000);
  }
}
