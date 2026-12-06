// Shared helpers for the tests that start the whole app.
//
// startApp() boots the real app against the real database, with a throw-away signing key made for this run,
// so tests can mint their own tokens. Requests are sent in memory (no network port).

import 'reflect-metadata';
import { exportSPKI, generateKeyPair, SignJWT } from 'jose';
import { Test } from '@nestjs/testing';
import { FastifyAdapter, NestFastifyApplication } from '@nestjs/platform-fastify';
import { Pool } from 'pg';
import { AppModule } from './app.module';
import { configureApp } from './bootstrap';
import { uuid7 } from './chassis/ids';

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
}

export async function startApp() {
  const { publicKey, privateKey } = await generateKeyPair('ES256');
  const publicPem = await exportSPKI(publicKey);
  Object.assign(process.env, {
    EURUS_PLATFORM_POSTGRES_URL: POSTGRES_URL,
    EURUS_PLATFORM_OIDC_ISSUER: ISSUER,
    EURUS_PLATFORM_JWT_PUBLIC_KEY: publicPem,
  });

  const moduleRef = await Test.createTestingModule({ imports: [AppModule] }).compile();
  const app = moduleRef.createNestApplication<NestFastifyApplication>(new FastifyAdapter());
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
      .setIssuedAt();
    if (!c.noExp) jwt.setExpirationTime(c.expiresIn ?? '5m');
    return jwt.sign(privateKey);
  }

  const platformToken = () => token({ tid: '_platform', roles: ['PlatformAdmin'] });

  async function call(method: string, url: string, opts: { token?: string; body?: unknown } = {}) {
    const headers: Record<string, string> = {};
    if (opts.token) headers.authorization = `Bearer ${opts.token}`;
    if (opts.body !== undefined) headers['content-type'] = 'application/json';
    const res = await app.inject({
      method: method as 'GET',
      url,
      headers,
      payload: opts.body === undefined ? undefined : JSON.stringify(opts.body),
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
      await pool.query('DELETE FROM platform.orgs WHERE org_key = $1', [k]);
    }
    await pool.end();
    await app.close();
  }

  return { app, pool, publicPem, call, token, platformToken, createTenant, close, trackOrg: (k: string) => orgKeys.push(k) };
}
