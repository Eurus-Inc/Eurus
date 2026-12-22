// Shared helpers for the tests that start the whole app.
//
// startApp() boots the real app against the real database, with a throw-away signing key made for this run,
// so tests can mint their own tokens. Requests are sent in memory (no network port).

import 'reflect-metadata';
import { exportJWK, exportSPKI, generateKeyPair, SignJWT } from 'jose';
import { Test } from '@nestjs/testing';
import { NestFastifyApplication } from '@nestjs/platform-fastify';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { Pool } from 'pg';
import { AppModule } from './app.module';
import { configureApp, createAdapter } from './bootstrap';
import { loadConfig } from './chassis/config';
import { uuid7 } from './chassis/ids';
import { Outbox } from './chassis/outbox';

export const ISSUER = 'http://test-issuer';
export const POSTGRES_URL = process.env.EURUS_PLATFORM_POSTGRES_URL ?? 'postgresql://eurus:eurus@localhost:5432/eurus';

/** What a test can put in a token. The extra switches let a test build a deliberately broken one. */
export interface Claims {
  /** Left out of the token when undefined. */
  tid?: string;
  oid?: string;
  roles: string[];
  sub?: string;
  aud?: string;
  iss?: string;
  expiresIn?: string;
  noExp?: boolean;
  /** Issued-at time in seconds since 1970; defaults to now. */
  iat?: number;
  /** Expiry in seconds since 1970; overrides expiresIn. */
  exp?: number;
}

export async function startApp() {
  const { publicKey, privateKey } = await generateKeyPair('ES256');
  const publicPem = await exportSPKI(publicKey);
  /** The same public key as a JWK, for tests that serve a key list (JWKS) like a real sign-in provider. */
  const publicJwk = { ...(await exportJWK(publicKey)), alg: 'ES256', use: 'sig' };
  // Uploaded files go to a throw-away folder, removed in close().
  const objectDir = mkdtempSync(join(tmpdir(), 'eurus-objects-'));
  Object.assign(process.env, {
    EURUS_PLATFORM_OBJECT_DIR: objectDir,
    // Tests drive the outbox by hand (outbox.pollAll()), so no timer runs in the background.
    EURUS_CONTROL_OUTBOX_DISABLED: '1',
    // Small, so the size limit can be tested without sending megabytes.
    EURUS_CONTROL_MAX_UPLOAD_BYTES: '5000',
    EURUS_PLATFORM_POSTGRES_URL: POSTGRES_URL,
    EURUS_PLATFORM_OIDC_ISSUER: ISSUER,
    EURUS_PLATFORM_JWT_PUBLIC_KEY: publicPem,
  });

  const moduleRef = await Test.createTestingModule({ imports: [AppModule] }).compile();
  const app = moduleRef.createNestApplication<NestFastifyApplication>(createAdapter(loadConfig()));
  configureApp(app);
  await app.init();
  await app.getHttpAdapter().getInstance().ready();

  const pool = new Pool({ connectionString: POSTGRES_URL, max: 2 });
  /** Every org a test creates, so close() can remove it and the database stays clean. */
  const orgKeys: string[] = [];

  async function token(c: Claims): Promise<string> {
    const jwt = new SignJWT({
      ...(c.tid ? { 'eurus.tid': c.tid } : {}),
      ...(c.oid ? { 'eurus.oid': c.oid } : {}),
      'eurus.roles': c.roles,
      'eurus.ctx': 'api',
    })
      .setProtectedHeader({ alg: 'ES256' })
      .setSubject(c.sub ?? uuid7())
      .setIssuer(c.iss ?? ISSUER)
      .setAudience(c.aud ?? 'eurus-api')
      .setIssuedAt(c.iat);
    if (c.exp !== undefined) jwt.setExpirationTime(c.exp);
    else if (!c.noExp) jwt.setExpirationTime(c.expiresIn ?? '5m');
    return jwt.sign(privateKey);
  }

  const platformToken = () => token({ tid: '_platform', roles: ['PlatformAdmin'] });

  /** `body` is sent as JSON. `raw` is sent as-is with `type` as its Content-Type (used for file uploads). */
  async function call(method: string, url: string, opts: { token?: string; body?: unknown; raw?: Buffer; type?: string; headers?: Record<string, string> } = {}) {
    const headers: Record<string, string> = { ...opts.headers };
    if (opts.token) headers.authorization = `Bearer ${opts.token}`;
    if (opts.type) headers['content-type'] = opts.type;
    else if (opts.body !== undefined) headers['content-type'] = 'application/json';
    const res = await app.inject({
      method: method as 'GET',
      url,
      headers,
      payload: opts.raw ?? (opts.body === undefined ? undefined : JSON.stringify(opts.body)),
    });
    let json: any;
    try {
      json = res.json();
    } catch {
      json = undefined;
    }
    return { status: res.statusCode, json, headers: res.headers };
  }

  /** Creates an organisation through the real API and returns a way to get tokens for it. */
  async function createTenant(roles: string[] = ['OrgAdmin']) {
    const orgKey = `t${Math.random().toString(36).slice(2, 10)}`;
    orgKeys.push(orgKey);
    const res = await call('POST', '/api/v1/orgs', { token: await platformToken(), body: { name: `Org ${orgKey}`, orgKey } });
    if (res.status !== 201) throw new Error(`createTenant failed: ${res.status} ${JSON.stringify(res.json)}`);
    const orgId = res.json.orgId as string;
    return {
      orgKey,
      orgId,
      token: (r: string[] = roles, sub?: string) => token({ tid: orgKey, oid: orgId, roles: r, sub }),
    };
  }

  /** Removes everything the test created, then shuts the app down. */
  async function close() {
    for (const k of orgKeys) {
      await pool.query(`DROP SCHEMA IF EXISTS "t_${k}" CASCADE`);
      await pool.query('DELETE FROM platform.inbox WHERE event_id IN (SELECT id FROM platform.outbox WHERE org_key = $1)', [k]);
      await pool.query('DELETE FROM platform.outbox_failures WHERE event_id IN (SELECT id FROM platform.outbox WHERE org_key = $1)', [k]);
      await pool.query('DELETE FROM platform.outbox WHERE org_key = $1', [k]);
      await pool.query('DELETE FROM platform.orgs WHERE org_key = $1', [k]);
    }
    await pool.end();
    await app.close();
    rmSync(objectDir, { recursive: true, force: true });
  }

  return { app, pool, publicPem, publicJwk, objectDir, outbox: app.get(Outbox), call, token, platformToken, createTenant, close, trackOrg: (k: string) => orgKeys.push(k) };
}
