// Who is calling, and which organisation ("tenant") they belong to.
//
// Every route is protected by AuthGuard unless it is marked @Public(). The guard reads the bearer token,
// checks it, and builds an AuthContext. From then on the tenant comes ONLY from that checked token
// (the `eurus.tid` claim). No header, query string or body can choose a tenant, which is what keeps one
// customer's data away from another's.
//
// Failure answers (decisions D-2a, D-2b, D-2l, written down in specs/identity.md):
//   - 401 when the TOKEN is at fault (forged, expired, too old, wrong issuer or audience, bad claims, unknown key).
//     The client always gets the same short text; the precise reason goes to the log only (S2).
//   - 503 with Retry-After when WE cannot check it (the sign-in provider's keys or our database are unreachable).
//     A provider outage must make clients retry, not log every user out (M1). Anything unexpected also counts as
//     503: an unknown error is never treated as "your token is bad".
//   - 403 when the caller is who they say, but may not perform the route's action (permissions.ts).
//   - 403 EUR-ORG-0403 when the token is good but its organisation is disabled (decision 0015, D-5p). A 401 would tell
//     the client to sign in again, which cannot help. The AI plane answers the same (contracts/conformance/tokens.json).

import { CanActivate, createParamDecorator, ExecutionContext, Inject, Injectable, Logger, SetMetadata } from '@nestjs/common';
import { Reflector } from '@nestjs/core';
import { createPublicKey, KeyObject } from 'node:crypto';
import { jwtVerify, JWTPayload } from 'jose';
import { CONFIG, Config } from './config';
import { Db } from './db';
import { isUuid } from './ids';
import { KeysUnavailableError, ResilientKeySet } from './jwks';
import { Migrator } from './migrate';
import { Action, can, PERMISSION_KEY } from './permissions';
import { forbidden, orgDisabled, Problem, unauthenticated, unavailable } from './problem';
import { currentRequest } from './request-context';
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

/** Marks a route (or a whole controller) as open to callers without a token, such as health checks. */
export const Public = () => SetMetadata(PUBLIC, true);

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

/** How long "this organisation is active" is remembered, so most requests skip the database lookup (D-2d). */
const ORG_CACHE_MS = 10_000;

/** The client text for every token fault. Saying which check failed would help an attacker tune a forgery. */
const TOKEN_NOT_VALID = 'Token is not valid';

/**
 * Why a token was refused. Logged (never shown to the client, never the token itself) so support can tell an
 * expired session from a misconfigured provider (S2). A fixed list keeps the log searchable.
 */
export type RefusalReason =
  | 'expired'
  | 'too_old'
  | 'issued_in_future'
  | 'claim_check_failed'
  | 'bad_signature'
  | 'malformed'
  | 'algorithm_not_allowed'
  | 'unknown_signing_key'
  | 'missing_claims'
  | 'platform_token_without_platform_admin'
  | 'platform_role_on_tenant_token'
  | 'bad_tenant_claims'
  | 'unknown_tenant'
  | 'tenant_not_active';

/** jose error codes that mean "the token is at fault" (D-2a). Anything else means we could not check it: 503. */
const TOKEN_FAULTS: Record<string, RefusalReason> = {
  ERR_JWT_EXPIRED: 'expired',
  ERR_JWT_CLAIM_VALIDATION_FAILED: 'claim_check_failed',
  ERR_JWS_SIGNATURE_VERIFICATION_FAILED: 'bad_signature',
  ERR_JWS_INVALID: 'malformed',
  ERR_JWT_INVALID: 'malformed',
  ERR_JOSE_ALG_NOT_ALLOWED: 'algorithm_not_allowed',
  ERR_JOSE_NOT_SUPPORTED: 'algorithm_not_allowed',
  ERR_JWKS_NO_MATCHING_KEY: 'unknown_signing_key',
  ERR_JWKS_MULTIPLE_MATCHING_KEYS: 'unknown_signing_key',
};

/** Allowed clock difference between this server and the sign-in provider. */
const CLOCK_TOLERANCE_S = 60;

@Injectable()
export class AuthGuard implements CanActivate {
  private readonly log = new Logger('Auth');
  /** Where signature keys come from: a provider's key list (JWKS), or one fixed public key for local work. */
  private readonly keys: KeyObject | ResilientKeySet | undefined;
  /** orgKey:orgId -> time until which "active" is trusted. Only successes are remembered. Per process (D-2d). */
  private readonly orgCache = new Map<string, number>();

  constructor(
    @Inject(CONFIG) private readonly config: Config,
    @Inject(Db) private readonly db: Db,
    @Inject(Reflector) private readonly reflector: Reflector,
    @Inject(Migrator) private readonly migrator: Migrator,
  ) {
    if (config.jwksUrl) this.keys = new ResilientKeySet(config.jwksUrl, undefined, undefined, (m) => this.log.warn(m));
    else if (config.jwtPublicKeyPem) this.keys = createPublicKey(config.jwtPublicKeyPem);
  }

  async canActivate(context: ExecutionContext): Promise<boolean> {
    // Look at the route first, then at its controller: @Public and @Permission work on either.
    const targets = [context.getHandler(), context.getClass()];
    if (this.reflector.getAllAndOverride<boolean>(PUBLIC, targets)) return true;

    const req = context.switchToHttp().getRequest();
    // The token is accepted only in the Authorization header, never in a query string (those end up in logs).
    const header: string | undefined = req.headers?.authorization;
    if (!header?.startsWith('Bearer ')) throw unauthenticated();
    // A server with no key cannot tell good tokens from bad ones. That is our fault, not the caller's: 503.
    if (!this.keys) throw unavailable('No token verification key is configured', 30);

    const payload = await this.verify(header.slice(7));
    const auth = await this.toAuth(payload);
    req.auth = auth;
    // For log lines only (request-context.ts): who is calling and for which tenant. Never read back for access checks.
    const logCtx = currentRequest();
    if (logCtx) {
      logCtx.userId = auth.userId;
      logCtx.orgKey = auth.tenant?.orgKey ?? '_platform';
    }

    // Every protected route names its action. A route that forgot is refused for everyone (fail closed).
    const action = this.reflector.getAllAndOverride<Action>(PERMISSION_KEY, targets);
    if (!action) {
      this.log.error(`route ${req.method} ${req.routeOptions?.url ?? req.url} has neither @Public nor @Permission; refused`);
      throw forbidden('Your role does not allow this');
    }
    if (!can({ roles: auth.roles, platform: auth.tenant === null }, action)) throw forbidden('Your role does not allow this');
    return true;
  }

  /** Checks the signature and the standard claims. Throws 401 for a bad token, 503 when it cannot be checked. */
  private async verify(token: string): Promise<JWTPayload> {
    const options = {
      issuer: this.config.oidcIssuer,
      audience: this.config.audience,
      clockTolerance: CLOCK_TOLERANCE_S,
      // Only these two signature types. This also rules out "none" (no signature) and shared-secret HS*
      // tokens, which an attacker could forge if they could trick us into using a public key as a secret.
      algorithms: ['ES256', 'RS256'],
      requiredClaims: ['exp', 'iat', 'sub'],
      // A token older than this is refused even if `exp` is later (D-2g).
      maxTokenAge: this.config.maxTokenAgeSeconds,
    };
    let payload: JWTPayload;
    try {
      // jose has separate call shapes for a fixed key and for a key list, hence the two branches.
      ({ payload } =
        this.keys instanceof KeyObject
          ? await jwtVerify(token, this.keys, options)
          : await jwtVerify(token, (this.keys as ResilientKeySet).getKey, options));
    } catch (err) {
      if (err instanceof KeysUnavailableError) {
        this.log.error(err.message);
        throw unavailable('Cannot verify tokens right now; try again shortly', 10);
      }
      const code = (err as { code?: string; claim?: string }).code ?? '';
      const reason = TOKEN_FAULTS[code];
      if (!reason) {
        // Not a known token fault: a network error, a bug, a library surprise. Never blame the caller for it.
        this.log.error(`token check failed unexpectedly: ${(err as Error).name}: ${(err as Error).message}`);
        throw unavailable('Cannot verify tokens right now; try again shortly', 10);
      }
      // jose reports a too-old token and a future `iat` as failures of the `iat` claim; give them their own reasons.
      if ((err as { claim?: string }).claim === 'iat') {
        throw this.refuse(/should be in the past/.test((err as Error).message) ? 'issued_in_future' : 'too_old');
      }
      throw this.refuse(reason);
    }
    // Note: with maxTokenAge set, jose itself refuses an `iat` more than the clock tolerance in the future
    // (mapped to 'issued_in_future' above); auth.test.ts proves it.
    return payload;
  }

  /**
   * Logs why a token was refused (with the request id from the log context) and returns the generic 401.
   * At info, not warn: a refused token is the caller's problem, not ours (MBD §5.9.10, decision 0015, D-5n).
   */
  private refuse(reason: RefusalReason): Problem {
    this.log.log(`token refused: ${reason}`);
    return unauthenticated(TOKEN_NOT_VALID);
  }

  /** Turns the claims of a verified token into an AuthContext, or throws 401 if they are not usable. */
  private async toAuth(p: JWTPayload): Promise<AuthContext> {
    const sub = p.sub;
    const tid = p['eurus.tid'];
    const oid = p['eurus.oid'];
    const rawRoles = p['eurus.roles'];
    if (typeof sub !== 'string' || typeof tid !== 'string' || !Array.isArray(rawRoles)) throw this.refuse('missing_claims');
    // A role name we do not know is ignored rather than trusted.
    const roles = rawRoles.filter((r): r is Role => (ROLES as readonly string[]).includes(r as string));
    const channel = typeof p['eurus.ctx'] === 'string' ? (p['eurus.ctx'] as string) : 'api';

    if (tid === '_platform') {
      // A platform token has no organisation, so it is only meaningful for platform administrators.
      if (!roles.includes('PlatformAdmin')) throw this.refuse('platform_token_without_platform_admin');
      return { userId: sub, roles, tenant: null, channel };
    }
    // PlatformAdmin belongs ONLY on platform tokens (M2, D-2h). On a tenant token it means the sign-in provider's role
    // mapping is wrong; refusing (rather than quietly dropping the role) makes that visible at once.
    if (roles.includes('PlatformAdmin')) throw this.refuse('platform_role_on_tenant_token');
    if (!isValidOrgKey(tid) || !isUuid(oid)) throw this.refuse('bad_tenant_claims');
    await this.assertActiveOrg(tid, oid);
    // A tenant whose schema failed to migrate at start-up must not be served on a half-migrated schema (D-1l).
    // 503 says "our side, try later", and the reason is in the platform-only readiness details.
    if (this.migrator.isUnavailable(tid)) throw unavailable('This organization is temporarily unavailable', 60);
    return { userId: sub, roles, tenant: { orgKey: tid, orgId: oid, userId: sub, roles }, channel };
  }

  /**
   * The token's organisation must exist, be active, and the id in the token must match the stored one.
   * The id check means a token cannot be reused for a different organisation that later gets the same key.
   *   - no such organisation (or another id): 401, the token names something that does not exist;
   *   - it exists but is not active: 403 EUR-ORG-0403 (D-5p);
   *   - the database cannot be asked: 503, never "allowed" (fail closed, D-2l).
   */
  private async assertActiveOrg(orgKey: string, orgId: string): Promise<void> {
    const cacheKey = `${orgKey}:${orgId}`;
    if ((this.orgCache.get(cacheKey) ?? 0) > Date.now()) return;
    let rows: { status: string }[];
    try {
      ({ rows } = await this.db.platformQuery<{ status: string }>(
        'SELECT status FROM platform.orgs WHERE org_key = $1 AND org_id = $2',
        [orgKey, orgId],
      ));
    } catch (err) {
      this.log.error(`organization check failed: ${(err as Error).message}`);
      throw unavailable('Cannot check the organization right now; try again shortly');
    }
    if (!rows.length) throw this.refuse('unknown_tenant');
    if (rows[0].status !== 'active') {
      this.log.log('token refused: tenant_not_active');
      throw orgDisabled();
    }
    // Only "active" is remembered, so a disabled organisation is refused again on the next request after the cache entry
    // ends (at most 10 s), and one that is re-enabled is let in on its next request.
    this.orgCache.set(cacheKey, Date.now() + ORG_CACHE_MS);
  }
}
