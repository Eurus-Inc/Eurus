import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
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
  const tables = await kit.pool.query('SELECT table_name FROM information_schema.tables WHERE table_schema = $1 ORDER BY 1', [`t_${t.orgKey}`]);
  assert.deepEqual(
    tables.rows.map((r) => r.table_name),
    ['_migrations', 'conversations', 'datasets', 'documents', 'messages'],
  );
});

test('a duplicate key is a conflict', async () => {
  const t = await kit.createTenant();
  const res = await kit.call('POST', '/api/v1/orgs', { token: await kit.platformToken(), body: { name: 'Again', orgKey: t.orgKey } });
  assert.equal(res.status, 409);
  assert.equal(res.json.code, 'EUR-ORG-0409');
});

test('only a PlatformAdmin can create organizations', async () => {
  const t = await kit.createTenant();
  const res = await kit.call('POST', '/api/v1/orgs', { token: await t.token(['OrgAdmin']), body: { name: 'Nope' } });
  assert.equal(res.status, 403);
});

test('validation: unknown fields and a bad key are rejected', async () => {
  const token = await kit.platformToken();
  const res = await kit.call('POST', '/api/v1/orgs', { token, body: { name: 'Fine', orgKey: 'Bad Key', extra: 1 } });
  assert.equal(res.status, 400);
  const codes = res.json.errors.map((e: any) => e.code).sort();
  assert.deepEqual(codes, ['pattern', 'unknown_field']);
  assert.equal((await kit.call('POST', '/api/v1/orgs', { token, body: { name: '!!' } })).status, 400);
});

test('current returns the caller\'s own organization', async () => {
  const t = await kit.createTenant();
  const res = await kit.call('GET', '/api/v1/orgs/current', { token: await t.token(['User']) });
  assert.equal(res.status, 200);
  assert.equal(res.json.orgKey, t.orgKey);
});

test('org keys are derived from names', () => {
  assert.equal(deriveOrgKey('Acme Corp, Inc.'), 'acmecorpinc');
  assert.equal(deriveOrgKey('x'.repeat(50)).length, 32);
});
