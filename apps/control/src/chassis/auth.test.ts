import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { startApp } from '../testkit';

let kit: Awaited<ReturnType<typeof startApp>>;
let tenant: Awaited<ReturnType<typeof kit.createTenant>>;

before(async () => {
  kit = await startApp();
  tenant = await kit.createTenant();
});
after(() => kit.close());

const isProblem = (r: { status: number; json: any; headers: any }, status: number, code = 'EUR-API-0401') => {
  assert.equal(r.status, status);
  assert.match(String(r.headers['content-type']), /application\/problem\+json/);
  assert.equal(r.json.code, code);
};

test('liveness and readiness are public', async () => {
  assert.equal((await kit.call('GET', '/healthz/live')).status, 200);
  const ready = await kit.call('GET', '/healthz/ready');
  assert.equal(ready.status, 200);
  assert.equal(ready.json.modules.length, 10);
});

test('a request without a token is rejected', async () => {
  isProblem(await kit.call('GET', '/api/v1/datasets'), 401);
});

test('an invalid token is rejected', async () => {
  isProblem(await kit.call('GET', '/api/v1/datasets', { token: 'not-a-jwt' }), 401);
});

test('a token signed by another key is rejected', async () => {
  const other = await startApp(); // creates its own key; its token must not be accepted by the first app
  const foreign = await other.token({ tid: tenant.orgKey, oid: tenant.orgId, roles: ['OrgAdmin'] });
  await other.close();
  // startApp replaced the process env, so restore this app's view by calling the first app directly
  isProblem(await kit.call('GET', '/api/v1/datasets', { token: foreign }), 401);
});

test('an expired token is rejected', async () => {
  const t = await kit.token({ tid: tenant.orgKey, oid: tenant.orgId, roles: ['OrgAdmin'], expiresIn: '-10m' });
  isProblem(await kit.call('GET', '/api/v1/datasets', { token: t }), 401);
});

test('the wrong audience and the wrong issuer are rejected', async () => {
  const base = { tid: tenant.orgKey, oid: tenant.orgId, roles: ['OrgAdmin'] };
  isProblem(await kit.call('GET', '/api/v1/datasets', { token: await kit.token({ ...base, aud: 'someone-else' }) }), 401);
  isProblem(await kit.call('GET', '/api/v1/datasets', { token: await kit.token({ ...base, iss: 'http://evil' }) }), 401);
});

test('a token for a tenant that does not exist is rejected', async () => {
  const t = await kit.token({ tid: 'nosuchorg', oid: '0193a000-0000-7000-8000-000000000000', roles: ['OrgAdmin'] });
  isProblem(await kit.call('GET', '/api/v1/datasets', { token: t }), 401);
});

test('a token whose org id does not match the tenant is rejected', async () => {
  const t = await kit.token({ tid: tenant.orgKey, oid: '0193a000-0000-7000-8000-000000000000', roles: ['OrgAdmin'] });
  isProblem(await kit.call('GET', '/api/v1/datasets', { token: t }), 401);
});

test('a platform token has no tenant, so tenant routes refuse it', async () => {
  isProblem(await kit.call('GET', '/api/v1/datasets', { token: await kit.platformToken() }), 403, 'EUR-API-0403');
});

test('a tenant supplied in a header or query is ignored; the token decides', async () => {
  const r = await kit.app.inject({
    method: 'GET',
    url: `/api/v1/orgs/current?orgKey=other&org_key=other`,
    headers: { authorization: `Bearer ${await tenant.token()}`, 'x-eurus-tenant': 'other' },
  });
  assert.equal(r.json().orgKey, tenant.orgKey);
});

test('a token with no expiry is rejected', async () => {
  const t = await kit.token({ tid: tenant.orgKey, oid: tenant.orgId, roles: ['OrgAdmin'], noExp: true });
  isProblem(await kit.call('GET', '/api/v1/datasets', { token: t }), 401);
});

test('a request with no credentials is refused before its body is read', async () => {
  const res = await kit.call('POST', '/api/v1/datasets/0193a000-0000-7000-8000-000000000001/documents?name=x.txt', {
    raw: Buffer.alloc(4000, 'a'),
    type: 'text/plain',
  });
  isProblem(res, 401);
});

test('malformed JSON and oversize bodies are problem+json too', async () => {
  const token = await tenant.token(['DatasetAdmin']);
  const bad = await kit.app.inject({
    method: 'POST',
    url: '/api/v1/datasets',
    headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json' },
    payload: '{"name": ',
  });
  assert.equal(bad.statusCode, 400);
  assert.match(String(bad.headers['content-type']), /application\/problem\+json/);
  assert.equal(bad.json().code, 'EUR-API-0400');

  const ds = (await kit.call('POST', '/api/v1/datasets', { token, body: { name: 'x' } })).json.datasetId;
  const big = await kit.call('POST', `/api/v1/datasets/${ds}/documents?name=big.txt`, { token, raw: Buffer.alloc(6000, 'a'), type: 'text/plain' });
  isProblem(big, 413, 'EUR-API-0413');
});

test('production refuses to start with default secrets', async () => {
  const { loadConfig } = await import('./config');
  assert.throws(() => loadConfig({ NODE_ENV: 'production' } as NodeJS.ProcessEnv), /must be set in production/);
  assert.doesNotThrow(() =>
    loadConfig({ NODE_ENV: 'production', EURUS_CONTROL_CURSOR_SECRET: 'x', EURUS_PLATFORM_POSTGRES_URL: 'postgresql://x' } as NodeJS.ProcessEnv),
  );
});
