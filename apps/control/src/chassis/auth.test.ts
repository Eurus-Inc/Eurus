// Token checks, tested through the real app. Each "rejected" test breaks exactly one rule,
// so a failing test points straight at the rule that stopped working.
import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { SignJWT } from 'jose';
import { startApp } from '../testkit';

let kit: Awaited<ReturnType<typeof startApp>>;
let tenant: Awaited<ReturnType<typeof kit.createTenant>>;
/** A route that any signed-in tenant user may call, used as the thing the tokens try to reach. */
const URL = '/api/v1/orgs/current';

before(async () => {
  kit = await startApp();
  tenant = await kit.createTenant();
});
after(() => kit.close());

/** Asserts a standard error: the status, the problem+json content type and the Eurus error code. */
const isProblem = (r: { status: number; json: any; headers: any }, status: number, code = 'EUR-API-0401') => {
  assert.equal(r.status, status);
  assert.match(String(r.headers['content-type']), /application\/problem\+json/);
  assert.equal(r.json.code, code);
};

test('a valid token is accepted', async () => {
  const r = await kit.call('GET', URL, { token: await tenant.token(['User']) });
  assert.equal(r.status, 200);
});

test('liveness and readiness are public', async () => {
  assert.equal((await kit.call('GET', '/healthz/live')).status, 200);
  const ready = await kit.call('GET', '/healthz/ready');
  assert.equal(ready.status, 200);
  assert.deepEqual(ready.json, { status: 'ok' });
});

test('a request without a token is rejected', async () => {
  isProblem(await kit.call('GET', URL), 401);
});

test('a token that is not a JWT is rejected', async () => {
  isProblem(await kit.call('GET', URL, { token: 'not-a-jwt' }), 401);
});

test('a token signed by another key is rejected', async () => {
  const other = await startApp(); // makes its own key; its tokens must not work on the first app
  const foreign = await other.token({ tid: tenant.orgKey, oid: tenant.orgId, roles: ['OrgAdmin'] });
  await other.close();
  isProblem(await kit.call('GET', URL, { token: foreign }), 401);
});

test('a token whose signature was tampered with is rejected', async () => {
  const t = await tenant.token();
  const [h, p, s] = t.split('.');
  // Change the first character of the signature: the payload is intact but the signature is wrong.
  const bad = `${h}.${p}.${s[0] === 'A' ? 'B' : 'A'}${s.slice(1)}`;
  isProblem(await kit.call('GET', URL, { token: bad }), 401);
});

test('a token whose payload was edited is rejected', async () => {
  const [h, p, s] = (await tenant.token(['User'])).split('.');
  const claims = JSON.parse(Buffer.from(p, 'base64url').toString());
  claims['eurus.roles'] = ['PlatformAdmin'];
  const edited = Buffer.from(JSON.stringify(claims)).toString('base64url');
  isProblem(await kit.call('GET', URL, { token: `${h}.${edited}.${s}` }), 401);
});

test('unsigned and shared-secret (HS256) tokens are rejected', async () => {
  const claims = { 'eurus.tid': tenant.orgKey, 'eurus.oid': tenant.orgId, 'eurus.roles': ['OrgAdmin'] };
  // "alg: none": a token with no signature at all.
  const none = `${Buffer.from('{"alg":"none"}').toString('base64url')}.${Buffer.from(
    JSON.stringify({ ...claims, sub: 'x', iss: 'http://test-issuer', aud: 'eurus-api', iat: 1, exp: 9999999999 }),
  ).toString('base64url')}.`;
  isProblem(await kit.call('GET', URL, { token: none }), 401);
  // The classic attack: sign with HS256 using the server's PUBLIC key text as the secret.
  const hs = await new SignJWT(claims)
    .setProtectedHeader({ alg: 'HS256' })
    .setSubject('x')
    .setIssuer('http://test-issuer')
    .setAudience('eurus-api')
    .setIssuedAt()
    .setExpirationTime('5m')
    .sign(new TextEncoder().encode(kit.publicPem));
  isProblem(await kit.call('GET', URL, { token: hs }), 401);
});

test('an expired token is rejected', async () => {
  const t = await kit.token({ tid: tenant.orgKey, oid: tenant.orgId, roles: ['OrgAdmin'], expiresIn: '-10m' });
  isProblem(await kit.call('GET', URL, { token: t }), 401);
});

test('a token with no expiry is rejected', async () => {
  const t = await kit.token({ tid: tenant.orgKey, oid: tenant.orgId, roles: ['OrgAdmin'], noExp: true });
  isProblem(await kit.call('GET', URL, { token: t }), 401);
});

test('the wrong audience and the wrong issuer are rejected', async () => {
  const base = { tid: tenant.orgKey, oid: tenant.orgId, roles: ['OrgAdmin'] };
  isProblem(await kit.call('GET', URL, { token: await kit.token({ ...base, aud: 'someone-else' }) }), 401);
  isProblem(await kit.call('GET', URL, { token: await kit.token({ ...base, iss: 'http://evil' }) }), 401);
});

test('a token without eurus.tid is rejected', async () => {
  isProblem(await kit.call('GET', URL, { token: await kit.token({ roles: ['OrgAdmin'] }) }), 401);
});

test('a token for a tenant that does not exist is rejected', async () => {
  const t = await kit.token({ tid: 'nosuchorg', oid: '0193a000-0000-7000-8000-000000000000', roles: ['OrgAdmin'] });
  isProblem(await kit.call('GET', URL, { token: t }), 401);
});

test('a token whose org id does not match the tenant is rejected', async () => {
  const t = await kit.token({ tid: tenant.orgKey, oid: '0193a000-0000-7000-8000-000000000000', roles: ['OrgAdmin'] });
  isProblem(await kit.call('GET', URL, { token: t }), 401);
});

test('a token without eurus.oid is rejected for a tenant (only _platform may omit it)', async () => {
  isProblem(await kit.call('GET', URL, { token: await kit.token({ tid: tenant.orgKey, roles: ['OrgAdmin'] }) }), 401);
});

test('a tenant that is not active is rejected', async () => {
  const t = await kit.createTenant(); // never called a tenant route, so nothing is cached for it yet
  await kit.pool.query("UPDATE platform.orgs SET status = 'disabled' WHERE org_key = $1", [t.orgKey]);
  isProblem(await kit.call('GET', URL, { token: await t.token() }), 401);
});

test('a platform token without PlatformAdmin is rejected', async () => {
  isProblem(await kit.call('GET', URL, { token: await kit.token({ tid: '_platform', roles: ['User'] }) }), 401);
});

test('a platform token has no tenant, so tenant routes refuse it with 403', async () => {
  isProblem(await kit.call('GET', URL, { token: await kit.platformToken() }), 403, 'EUR-API-0403');
});

test('an unknown role name is ignored, not trusted', async () => {
  const t = await tenant.token(['Superuser']);
  isProblem(await kit.call('POST', '/api/v1/orgs', { token: t, body: { name: 'Nope' } }), 403, 'EUR-API-0403');
});

test('a tenant supplied in a header is ignored, and one in the query is refused; the token decides', async () => {
  const other = await kit.createTenant();
  const r = await kit.app.inject({
    method: 'GET',
    url: URL,
    headers: { authorization: `Bearer ${await tenant.token()}`, 'x-eurus-tenant': other.orgKey, 'x-tenant-id': other.orgKey },
  });
  assert.equal(r.json().orgKey, tenant.orgKey);
  // The route declares no query parameters, so an attempt to pass a tenant there is refused outright (query-params.ts).
  const q = await kit.call('GET', `${URL}?orgKey=${other.orgKey}`, { token: await tenant.token() });
  isProblem(q, 400, 'EUR-API-0400');
});

test('a tenant that failed to migrate at start-up gets 503 until it is fixed', async () => {
  const { Migrator } = await import('./migrate');
  const t = await kit.createTenant();
  const failed = (kit.app.get(Migrator) as unknown as { failed: Map<string, string> }).failed;
  failed.set(t.orgKey, 'simulated failure');
  try {
    isProblem(await kit.call('GET', URL, { token: await t.token() }), 503, 'EUR-API-0503');
    // Other tenants are not affected.
    assert.equal((await kit.call('GET', URL, { token: await tenant.token() })).status, 200);
  } finally {
    failed.delete(t.orgKey);
  }
  assert.equal((await kit.call('GET', URL, { token: await t.token() })).status, 200);
});
