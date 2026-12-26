// What callers see when WE cannot check their token (review item M1, decisions D-2a, D-2i, D-2l): 503 "try later"
// with a Retry-After header, never 401 "sign in again". A small local HTTP server plays the sign-in provider's
// key-list (JWKS) endpoint; the database failure is simulated with a stub, because the real one cannot be unplugged
// inside a test.
import 'reflect-metadata';
import assert from 'node:assert/strict';
import { createServer, Server } from 'node:http';
import { AddressInfo } from 'node:net';
import { test } from 'node:test';
import { Reflector } from '@nestjs/core';
import { exportSPKI, generateKeyPair, SignJWT } from 'jose';
import { startApp } from '../testkit';
import { AuthGuard } from './auth';
import { loadConfig } from './config';
import { Db } from './db';
import { Migrator } from './migrate';
import { PERMISSION_KEY } from './permissions';
import { Problem } from './problem';

const URL = '/api/v1/orgs/current';

function serveJwks(body: () => unknown): Promise<{ server: Server; url: string }> {
  const server = createServer((_req, res) => {
    res.setHeader('content-type', 'application/json');
    res.end(JSON.stringify(body()));
  });
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve({ server, url: `http://127.0.0.1:${(server.address() as AddressInfo).port}/jwks` })));
}

test('with a reachable key list, tokens are verified through it (the production path)', async () => {
  let jwk: unknown;
  const { server, url } = await serveJwks(() => ({ keys: [jwk] }));
  process.env.EURUS_PLATFORM_OIDC_JWKS_URL = url;
  const kit = await startApp();
  try {
    jwk = kit.publicJwk;
    const t = await kit.createTenant();
    assert.equal((await kit.call('GET', URL, { token: await t.token(['User']) })).status, 200);
    // The provider goes away; the keys already fetched keep working (the outage window, up to 1 h).
    await new Promise<void>((r) => server.close(() => r()));
    assert.equal((await kit.call('GET', URL, { token: await t.token(['User']) })).status, 200);
  } finally {
    delete process.env.EURUS_PLATFORM_OIDC_JWKS_URL;
    server.close();
    await kit.close();
  }
});

test('when the key list cannot be fetched at all, a valid-looking token gets 503 with Retry-After, not 401', async () => {
  // A port that nothing listens on: the "provider" is down from the start.
  const { server, url } = await serveJwks(() => ({ keys: [] }));
  await new Promise<void>((r) => server.close(() => r()));
  process.env.EURUS_PLATFORM_OIDC_JWKS_URL = url;
  const kit = await startApp();
  try {
    // Creating a tenant needs a platform token, which also cannot be checked while the keys are unavailable.
    const t = await kit.createTenant().catch(() => null);
    assert.equal(t, null, 'even the platform token cannot be checked while the keys are unavailable');
    const res = await kit.call('GET', URL, { token: await kit.platformToken() });
    assert.equal(res.status, 503);
    assert.equal(res.json.code, 'EUR-API-0503');
    assert.equal(res.json.retryable, true);
    assert.ok(Number(res.headers['retry-after']) > 0, 'Retry-After tells the client when to try again');
  } finally {
    delete process.env.EURUS_PLATFORM_OIDC_JWKS_URL;
    await kit.close();
  }
});

/** A guard with a real key, a stubbed database and a fake route, so single failures can be forced. */
async function unitGuard(db: Partial<Db>, action: string | null = 'org.read') {
  const { publicKey, privateKey } = await generateKeyPair('ES256');
  const config = loadConfig({ ...process.env, EURUS_PLATFORM_JWT_PUBLIC_KEY: await exportSPKI(publicKey), EURUS_PLATFORM_OIDC_ISSUER: 'http://iss' });
  const migrator = { isUnavailable: () => false } as unknown as Migrator;
  const guard = new AuthGuard(config, db as Db, new Reflector(), migrator);
  const handler = () => undefined;
  if (action) Reflect.defineMetadata(PERMISSION_KEY, action, handler);
  const token = await new SignJWT({ 'eurus.tid': 'acme', 'eurus.oid': '0193a000-0000-7000-8000-000000000001', 'eurus.roles': ['User'] })
    .setProtectedHeader({ alg: 'ES256' })
    .setSubject('u1')
    .setIssuer('http://iss')
    .setAudience('eurus-api')
    .setIssuedAt()
    .setExpirationTime('5m')
    .sign(privateKey);
  const context = {
    getHandler: () => handler,
    getClass: () => class {},
    switchToHttp: () => ({ getRequest: () => ({ headers: { authorization: `Bearer ${token}` }, method: 'GET', url: URL }) }),
  };
  return { guard, context: context as never };
}

const activeOrgDb = { platformQuery: async () => ({ rowCount: 1, rows: [{ status: 'active' }] }) } as unknown as Partial<Db>;
const is503 = (e: unknown) => e instanceof Problem && e.getStatus() === 503 && e.retryAfterSeconds !== undefined;

test('an unexpected error while checking the token is 503, never blamed on the caller as 401', async () => {
  const { guard, context } = await unitGuard(activeOrgDb);
  (guard as unknown as { keys: unknown }).keys = { getKey: async () => { throw new TypeError('library surprise'); } };
  await assert.rejects(guard.canActivate(context), is503);
});

test('a protected route that names no permission is refused for everyone (fail closed)', async () => {
  const { guard, context } = await unitGuard(activeOrgDb, null);
  await assert.rejects(guard.canActivate(context), (e: unknown) => e instanceof Problem && e.getStatus() === 403);
  const named = await unitGuard(activeOrgDb, 'org.read');
  assert.equal(await named.guard.canActivate(named.context), true);
});

test('when the database cannot confirm the organisation, the answer is 503, not 500 and not "allowed"', async () => {
  const { guard, context } = await unitGuard({ platformQuery: async () => { throw new Error('connection terminated'); } } as unknown as Partial<Db>);
  await assert.rejects(guard.canActivate(context), is503);
});
