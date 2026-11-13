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
