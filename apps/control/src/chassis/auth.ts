// Who is calling, and which organisation ("tenant") they belong to.
//
// Every route is protected by AuthGuard unless it is marked @Public(). The guard reads the bearer token,
// checks it, and builds an AuthContext. From then on the tenant comes ONLY from that checked token
// (the `eurus.tid` claim). No header, query string or body can choose a tenant, which is what keeps one
// customer's data away from another's.

import { CanActivate, createParamDecorator, ExecutionContext, Inject, Injectable, SetMetadata } from '@nestjs/common';
import { Reflector } from '@nestjs/core';
import { createPublicKey, KeyObject } from 'node:crypto';
import { createRemoteJWKSet, jwtVerify, JWTVerifyGetKey } from 'jose';
import { CONFIG, Config } from './config';
import { Db } from './db';
import { Migrator } from './migrate';
import { currentRequest } from './request-context';
import { isUuid } from './ids';
import { forbidden, Problem, unauthenticated } from './problem';
import { isValidOrgKey, ROLES, Role, TenantContext } from './tenant-context';

/** What the guard learned about the caller. Stored on the request for controllers to use. */
export interface AuthContext {
  userId: string;
  roles: readonly Role[];
  /** null for a platform-only token (`eurus.tid` = "_platform"), which belongs to no organisation. */
  tenant: TenantContext | null;
  /** Where the call came from (api, web, widget...). Defaults to "api". */
  channel: string;
}

const PUBLIC = 'eurus:public';
const ROLES_KEY = 'eurus:roles';

/** Marks a route (or a whole controller) as open to callers without a token, such as health checks. */
export const Public = () => SetMetadata(PUBLIC, true);

/** The caller needs at least one of these roles. A route without it accepts any signed-in tenant user. */
export const RolesAllowed = (...roles: Role[]) => SetMetadata(ROLES_KEY, roles);

/** Gives a controller method the full AuthContext of the request. */
export const Auth = createParamDecorator((_: unknown, ctx: ExecutionContext): AuthContext => {
  return ctx.switchToHttp().getRequest().auth;
});

/** Gives a controller method the caller's tenant. A platform-only token has none, so it is refused with 403. */
export const Tenant = createParamDecorator((_: unknown, ctx: ExecutionContext): TenantContext => {
  const tenant = (ctx.switchToHttp().getRequest().auth as AuthContext | undefined)?.tenant;
  if (!tenant) throw forbidden('This route needs a tenant token');
  return tenant;
});

/** How long "this organisation is active" is remembered, so most requests skip the database lookup. */
const ORG_CACHE_MS = 10_000;

@Injectable()
export class AuthGuard implements CanActivate {
  /** Where signature keys come from: a provider's key list (JWKS), or one fixed public key for local work. */
  private readonly keys: KeyObject | JWTVerifyGetKey | undefined;
  /** orgKey:orgId -> time until which "active" is trusted. Only successes are remembered. */
  private readonly orgCache = new Map<string, number>();

  constructor(
    @Inject(CONFIG) private readonly config: Config,
    @Inject(Db) private readonly db: Db,
    @Inject(Reflector) private readonly reflector: Reflector,
    @Inject(Migrator) private readonly migrator: Migrator,
  ) {
    if (config.jwksUrl) this.keys = createRemoteJWKSet(new URL(config.jwksUrl));
    else if (config.jwtPublicKeyPem) this.keys = createPublicKey(config.jwtPublicKeyPem);
  }

  async canActivate(context: ExecutionContext): Promise<boolean> {
    // Look at the route first, then at its controller: @Public and @RolesAllowed work on either.
    const targets = [context.getHandler(), context.getClass()];
    if (this.reflector.getAllAndOverride<boolean>(PUBLIC, targets)) return true;

    const req = context.switchToHttp().getRequest();
    // The token is accepted only in the Authorization header, never in a query string (those end up in logs).
    const header: string | undefined = req.headers?.authorization;
    if (!header?.startsWith('Bearer ')) throw unauthenticated();
    // A server with no key cannot tell good tokens from bad ones. That is our fault, not the caller's: 503.
    if (!this.keys) throw new Problem(503, 'EUR-API-0503', 'No token verification key is configured');

    let payload: Record<string, unknown>;
    try {
      const options = {
        issuer: this.config.oidcIssuer,
        audience: this.config.audience,
        // Allow 60 s of clock difference between this server and the sign-in provider.
        clockTolerance: 60,
        // Only these two signature types. This also rules out "none" (no signature) and shared-secret HS*
        // tokens, which an attacker could forge if they could trick us into using a public key as a secret.
        algorithms: ['ES256', 'RS256'],
        requiredClaims: ['exp', 'iat', 'sub'],
      };
      const token = header.slice(7);
      // jose has separate call shapes for a fixed key and for a key list, hence the two branches.
      ({ payload } =
        this.keys instanceof KeyObject
          ? await jwtVerify(token, this.keys, options)
          : await jwtVerify(token, this.keys, options));
    } catch {
      // Expired, wrong issuer, wrong audience, bad signature: the caller gets the same answer for all of them.
      throw unauthenticated('Token is not valid');
    }

    const auth = await this.toAuth(payload);
    req.auth = auth;
    // For log lines only (request-context.ts): who is calling and for which tenant. Never read back for access checks.
    const logCtx = currentRequest();
    if (logCtx) {
      logCtx.userId = auth.userId;
      logCtx.orgKey = auth.tenant?.orgKey ?? '_platform';
    }

    const needed = this.reflector.getAllAndOverride<Role[]>(ROLES_KEY, targets);
    if (needed?.length && !needed.some((r) => auth.roles.includes(r))) throw forbidden('Your role does not allow this');
    return true;
  }

  /** Turns the claims of a verified token into an AuthContext, or throws 401 if they are not usable. */
  private async toAuth(p: Record<string, unknown>): Promise<AuthContext> {
    const sub = p.sub;
    const tid = p['eurus.tid'];
    const oid = p['eurus.oid'];
    const rawRoles = p['eurus.roles'];
    if (typeof sub !== 'string' || typeof tid !== 'string' || !Array.isArray(rawRoles)) {
      throw unauthenticated('Token is missing required claims');
    }
    // A role name we do not know is ignored rather than trusted.
    const roles = rawRoles.filter((r): r is Role => (ROLES as readonly string[]).includes(r as string));
    const channel = typeof p['eurus.ctx'] === 'string' ? (p['eurus.ctx'] as string) : 'api';

    if (tid === '_platform') {
      // A platform token has no organisation, so it is only meaningful for platform administrators.
      if (!roles.includes('PlatformAdmin')) throw unauthenticated('Platform token without PlatformAdmin');
      return { userId: sub, roles, tenant: null, channel };
    }
    if (!isValidOrgKey(tid) || !isUuid(oid)) throw unauthenticated('Token tenant claims are not valid');
    await this.assertActiveOrg(tid, oid);
    // A tenant whose schema failed to migrate at start-up must not be served on a half-migrated schema (D-1l).
    // 503 says "our side, try later", and the reason is in the platform-only readiness details.
    if (this.migrator.isUnavailable(tid)) throw new Problem(503, 'EUR-API-0503', 'This organization is temporarily unavailable');
    return { userId: sub, roles, tenant: { orgKey: tid, orgId: oid, userId: sub, roles }, channel };
  }

  /**
   * The token's organisation must exist, be active, and the id in the token must match the stored one.
   * The id check means a token cannot be reused for a different organisation that later gets the same key.
   */
  private async assertActiveOrg(orgKey: string, orgId: string): Promise<void> {
    const cacheKey = `${orgKey}:${orgId}`;
    if ((this.orgCache.get(cacheKey) ?? 0) > Date.now()) return;
    const { rowCount } = await this.db.platformQuery(
      "SELECT 1 FROM platform.orgs WHERE org_key = $1 AND org_id = $2 AND status = 'active'",
      [orgKey, orgId],
    );
    if (!rowCount) throw unauthenticated('Token tenant is not active');
    this.orgCache.set(cacheKey, Date.now() + ORG_CACHE_MS);
  }
}
