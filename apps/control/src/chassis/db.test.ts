// Tests for db.ts against a real PostgreSQL. Two throw-away tenant schemas are created with one table each,
// and removed again at the end, so the tests prove that a tenant really cannot see another tenant's rows.
import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { after, before, test } from 'node:test';
import { loadConfig } from './config';
import { Db } from './db';
import { TenantContext } from './tenant-context';
import { uuid7 } from './ids';

const db = new Db(loadConfig());
const suffix = randomBytes(3).toString('hex');
const keyA = `dba${suffix}`;
const keyB = `dbb${suffix}`;
const ctx = (orgKey: string): TenantContext => ({ orgKey, orgId: uuid7(), userId: uuid7(), roles: ['User'] });

before(async () => {
  for (const key of [keyA, keyB]) {
    await db.pool.query(`CREATE SCHEMA "t_${key}"`);
    await db.pool.query(`CREATE TABLE "t_${key}".notes (body text)`);
    await db.pool.query(`INSERT INTO "t_${key}".notes VALUES ($1)`, [`note of ${key}`]);
  }
});

after(async () => {
  for (const key of [keyA, keyB]) await db.pool.query(`DROP SCHEMA "t_${key}" CASCADE`);
  await db.onModuleDestroy();
});

test('withTenant only sees the tenant own schema', async () => {
  const a = await db.withTenant(ctx(keyA), (tx) => tx.query('SELECT body FROM notes'));
  assert.deepEqual(a.rows, [{ body: `note of ${keyA}` }]);
  const b = await db.withTenant(ctx(keyB), (tx) => tx.query('SELECT body FROM notes'));
  assert.deepEqual(b.rows, [{ body: `note of ${keyB}` }]);
});

test('the schema choice does not leak to the next use of the same connection', async () => {
  await db.withTenant(ctx(keyA), (tx) => tx.query('SELECT 1'));
  const path = await db.pool.query('SHOW search_path');
  assert.ok(!String(path.rows[0].search_path).includes(keyA));
});

test('a tenant key that is not a plain identifier is refused before any SQL runs', async () => {
  for (const bad of ['a"; DROP SCHEMA platform; --', 'AB', 'a', '', 'has space', 'x'.repeat(33)]) {
    await assert.rejects(db.withTenant(ctx(bad), async () => 'ran'), /invalid tenant/, bad);
  }
});

test('a failure rolls the whole transaction back', async () => {
  await assert.rejects(
    db.withTenant(ctx(keyA), async (tx) => {
      await tx.query(`INSERT INTO notes VALUES ('should vanish')`);
      throw new Error('boom');
    }),
    /boom/,
  );
  const rows = await db.withTenant(ctx(keyA), (tx) => tx.query('SELECT body FROM notes'));
  assert.equal(rows.rowCount, 1);
});

test('a failing idle connection does not crash the process', async () => {
  const original = console.error;
  const seen: unknown[][] = [];
  console.error = (...a: unknown[]) => { seen.push(a); };
  try {
    // The pool emits 'error' when an idle client fails; with no listener Node would throw here.
    assert.doesNotThrow(() => db.pool.emit('error', new Error('terminating connection')));
  } finally {
    console.error = original;
  }
  assert.equal(seen.length, 1);
});

test('the connection is returned to the pool after a failure', async () => {
  for (let i = 0; i < 15; i++) await db.transaction(async () => { throw new Error('x'); }).catch(() => undefined);
  const r = await db.transaction((tx) => tx.query('SELECT 1 AS one'));
  assert.equal(r.rows[0].one, 1);
});
