// The tenant module through the real app and the real database.
import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { replaceTenantMigrationsForTests } from '../../chassis/migrate';
import { startApp } from '../../testkit';
import { deriveOrgKey } from './tenant.service';

let kit: Awaited<ReturnType<typeof startApp>>;
before(async () => {
  kit = await startApp();
});
after(() => kit.close());

test('a PlatformAdmin creates an organization and its schema', async () => {
  const t = await kit.createTenant();
  const { rows } = await kit.pool.query('SELECT schema_name FROM information_schema.schemata WHERE schema_name = $1', [`t_${t.orgKey}`]);
  assert.equal(rows.length, 1);
  // Provisioning runs every module's migrations: the bookkeeping table plus the tables each module owns.
  // (Only the modules built so far have tables. This list grows with each step.)
  const tables = await kit.pool.query('SELECT table_name FROM information_schema.tables WHERE table_schema = $1 ORDER BY 1', [`t_${t.orgKey}`]);
  assert.deepEqual(tables.rows.map((r: { table_name: string }) => r.table_name), ['_migrations', 'conversation_settings', 'conversations', 'datasets', 'documents', 'message_feedback', 'messages', 'turn_requests', 'turns']);
});

test('the response has the contract shape and a UUIDv7 id', async () => {
  const key = `t${Math.random().toString(36).slice(2, 10)}`;
  kit.trackOrg(key);
  const res = await kit.call('POST', '/api/v1/orgs', { token: await kit.platformToken(), body: { name: 'Shape Test', orgKey: key } });
  assert.equal(res.status, 201);
  assert.deepEqual(Object.keys(res.json).sort(), ['createdAt', 'name', 'orgId', 'orgKey', 'status']);
  assert.equal(res.json.status, 'active');
  assert.match(res.json.orgId, /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab]/);
  assert.ok(!Number.isNaN(Date.parse(res.json.createdAt)));
});

test('the key is derived from the name when omitted', async () => {
  const name = `Derive ${Math.random().toString(36).slice(2, 8)} Corp`;
  const key = deriveOrgKey(name);
  kit.trackOrg(key);
  const res = await kit.call('POST', '/api/v1/orgs', { token: await kit.platformToken(), body: { name } });
  assert.equal(res.status, 201);
  assert.equal(res.json.orgKey, key);
});

test('a duplicate key is a conflict', async () => {
  const t = await kit.createTenant();
  const res = await kit.call('POST', '/api/v1/orgs', { token: await kit.platformToken(), body: { name: 'Again', orgKey: t.orgKey } });
  assert.equal(res.status, 409);
  assert.equal(res.json.code, 'EUR-ORG-0409');
});

test('only a PlatformAdmin can create organizations; no token is 401', async () => {
  const t = await kit.createTenant();
  const forbidden = await kit.call('POST', '/api/v1/orgs', { token: await t.token(['OrgAdmin']), body: { name: 'Nope' } });
  assert.equal(forbidden.status, 403);
  assert.equal(forbidden.json.code, 'EUR-API-0403');
  const anon = await kit.call('POST', '/api/v1/orgs', { body: { name: 'Nope' } });
  assert.equal(anon.status, 401);
  assert.match(String(anon.headers['content-type']), /application\/problem\+json/);
});

test('validation: unknown fields and a bad key are rejected', async () => {
  const token = await kit.platformToken();
  const res = await kit.call('POST', '/api/v1/orgs', { token, body: { name: 'Fine', orgKey: 'Bad Key', extra: 1 } });
  assert.equal(res.status, 400);
  assert.deepEqual(res.json.errors.map((e: { code: string }) => e.code).sort(), ['pattern', 'unknown_field']);
  assert.equal((await kit.call('POST', '/api/v1/orgs', { token, body: { name: '!!' } })).status, 400);
});

test('a name that cannot produce a key points at the name field', async () => {
  const res = await kit.call('POST', '/api/v1/orgs', { token: await kit.platformToken(), body: { name: '日本語の会社' } });
  assert.equal(res.status, 400);
  assert.equal(res.json.errors[0].pointer, '/name');
});

test('malformed JSON is a problem+json 400', async () => {
  const r = await kit.app.inject({
    method: 'POST',
    url: '/api/v1/orgs',
    headers: { authorization: `Bearer ${await kit.platformToken()}`, 'content-type': 'application/json' },
    payload: '{"name": ',
  });
  assert.equal(r.statusCode, 400);
  assert.match(String(r.headers['content-type']), /application\/problem\+json/);
  assert.equal(r.json().code, 'EUR-API-0400');
});

test('a failed provisioning leaves no org row and no schema', async () => {
  // A module whose tenant migration is broken makes the last provisioning step fail.
  replaceTenantMigrationsForTests('broken', [{ version: 1, sql: 'THIS IS NOT SQL' }]);
  const key = `t${Math.random().toString(36).slice(2, 10)}`;
  kit.trackOrg(key);
  try {
    const res = await kit.call('POST', '/api/v1/orgs', { token: await kit.platformToken(), body: { name: 'Will Fail', orgKey: key } });
    assert.equal(res.status, 500);
    assert.equal(res.json.code, 'EUR-API-0500');
  } finally {
    replaceTenantMigrationsForTests('broken', []);
  }
  const row = await kit.pool.query('SELECT 1 FROM platform.orgs WHERE org_key = $1', [key]);
  const schema = await kit.pool.query('SELECT 1 FROM information_schema.schemata WHERE schema_name = $1', [`t_${key}`]);
  assert.equal(row.rowCount, 0);
  assert.equal(schema.rowCount, 0);
});

test("current returns the caller's own organization, never another", async () => {
  const a = await kit.createTenant();
  const b = await kit.createTenant();
  const ra = await kit.call('GET', '/api/v1/orgs/current', { token: await a.token(['User']) });
  const rb = await kit.call('GET', '/api/v1/orgs/current', { token: await b.token(['User']) });
  assert.equal(ra.status, 200);
  assert.equal(ra.json.orgKey, a.orgKey);
  assert.equal(ra.json.orgId, a.orgId);
  assert.equal(rb.json.orgKey, b.orgKey);
});

test('org keys are derived from names', () => {
  assert.equal(deriveOrgKey('Acme Corp, Inc.'), 'acmecorpinc');
  assert.equal(deriveOrgKey('x'.repeat(50)).length, 32);
});

test('reserved words cannot be org keys, whether given or derived from the name (D-2m)', async () => {
  const token = await kit.platformToken();
  const given = await kit.call('POST', '/api/v1/orgs', { token, body: { name: 'Sneaky', orgKey: 'platform' } });
  assert.equal(given.status, 400);
  assert.deepEqual(given.json.errors, [{ pointer: '/orgKey', code: 'reserved', message: 'This key is reserved; choose another' }]);
  const derived = await kit.call('POST', '/api/v1/orgs', { token, body: { name: 'Admin' } });
  assert.equal(derived.status, 400);
  assert.equal(derived.json.errors[0].pointer, '/name');
});
