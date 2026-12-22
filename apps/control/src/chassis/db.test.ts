// Tests for db.ts against a real PostgreSQL. Two throw-away tenant schemas are created with one table each,
// and removed again at the end, so the tests prove that a tenant really cannot see another tenant's rows.
// A second, deliberately small Db (3 connections, short limits) proves the pool settings: no setting leaks from
// one use of a connection to the next, and the time limits really reach PostgreSQL.
import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { after, before, test } from 'node:test';
import { loadConfig } from './config';
import { Db } from './db';
import { TenantContext } from './tenant-context';
import { uuid7 } from './ids';

const db = new Db(loadConfig());
/** 3 connections and a 300 ms statement limit. */
const small = new Db(loadConfig({ ...process.env, EURUS_CONTROL_DB_POOL_MAX: '3', EURUS_CONTROL_DB_STATEMENT_TIMEOUT_MS: '300' }));
const suffix = randomBytes(3).toString('hex');
const keyA = `dba${suffix}`;
const keyB = `dbb${suffix}`;
const ctx = (orgKey: string): TenantContext => ({ orgKey, orgId: uuid7(), userId: uuid7(), roles: ['User'] });

before(async () => {
  for (const key of [keyA, keyB]) {
    await db.platformQuery(`CREATE SCHEMA "t_${key}"`);
    await db.platformQuery(`CREATE TABLE "t_${key}".notes (body text)`);
    await db.platformQuery(`INSERT INTO "t_${key}".notes VALUES ($1)`, [`note of ${key}`]);
  }
});

after(async () => {
  for (const key of [keyA, keyB]) await db.platformQuery(`DROP SCHEMA "t_${key}" CASCADE`);
  await db.close();
  await small.close();
});

test('withTenant only sees the tenant own schema', async () => {
  const a = await db.withTenant(ctx(keyA), (tx) => tx.query('SELECT body FROM notes'));
  assert.deepEqual(a.rows, [{ body: `note of ${keyA}` }]);
  const b = await db.withTenant(ctx(keyB), (tx) => tx.query('SELECT body FROM notes'));
  assert.deepEqual(b.rows, [{ body: `note of ${keyB}` }]);
});

test('the schema choice does not leak to the next use of the same connection', async () => {
  await db.withTenant(ctx(keyA), (tx) => tx.query('SELECT 1'));
  const path = await db.platformQuery('SHOW search_path');
  assert.ok(!String(path.rows[0].search_path).includes(keyA));
});

test('no pooled connection keeps a tenant setting after heavy mixed use (leak guard over EVERY connection)', async () => {
  // Many tenant transactions in parallel, so all 3 connections of the small pool are used for both tenants.
  await Promise.all(
    Array.from({ length: 30 }, (_, i) => small.withTenant(ctx(i % 2 ? keyA : keyB), (tx) => tx.query('SELECT body FROM notes'))),
  );
  // Now hold all 3 connections at the same moment, so each one is inspected (not the same connection three times).
  let release!: () => void;
  const gate = new Promise<void>((r) => (release = r));
  let arrived = 0;
  const seen = Promise.all(
    [1, 2, 3].map(() =>
      small.transaction(async (tx) => {
        const { rows } = await tx.query(
          "SELECT pg_backend_pid() AS pid, current_setting('search_path') AS path, current_setting('statement_timeout') AS st",
        );
        if (++arrived === 3) release();
        await gate;
        return rows[0];
      }),
    ),
  );
  const rows = await seen;
  assert.equal(new Set(rows.map((r) => r.pid)).size, 3, 'three different connections were inspected');
  for (const r of rows) {
    assert.ok(!r.path.includes(keyA) && !r.path.includes(keyB), `connection ${r.pid} kept a tenant search_path: ${r.path}`);
    assert.equal(r.st, '300ms', 'the statement limit is still the configured one');
  }
});

test('a statement that runs longer than the limit is cancelled', async () => {
  await assert.rejects(small.platformQuery('SELECT pg_sleep(1)'), /statement timeout/);
  // The pool recovers: the next statement works.
  assert.equal((await small.platformQuery('SELECT 1 AS one')).rows[0].one, 1);
});

test('a transaction left idle longer than the limit is ended by the database, without crashing the process', async () => {
  const idle = new Db(loadConfig({ ...process.env, EURUS_CONTROL_DB_POOL_MAX: '1', EURUS_CONTROL_DB_IDLE_IN_TX_TIMEOUT_MS: '300' }));
  try {
    await assert.rejects(
      idle.transaction(async (tx) => {
        await tx.query('SELECT 1');
        await new Promise((r) => setTimeout(r, 800)); // idle inside the transaction, past the 300 ms limit
        await tx.query('SELECT 1');
      }),
    );
    // The broken connection was thrown away, not reused: the only slot in this pool works again.
    assert.equal((await idle.platformQuery('SELECT 1 AS one')).rows[0].one, 1);
  } finally {
    await idle.close();
  }
});

test('connections identify themselves as eurus-control', async () => {
  const r = await db.platformQuery("SELECT current_setting('application_name') AS name");
  assert.equal(r.rows[0].name, 'eurus-control');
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

test('a failing idle connection does not crash the process', () => {
  // The pool emits 'error' when an idle client fails; with no listener Node would throw here.
  // The pool is private, so the test reaches it the way only a test may.
  const pool = (db as unknown as { pool: NodeJS.EventEmitter }).pool;
  assert.doesNotThrow(() => pool.emit('error', new Error('terminating connection')));
});

test('the connection is returned to the pool after a failure', async () => {
  for (let i = 0; i < 15; i++) await small.transaction(async () => { throw new Error('x'); }).catch(() => undefined);
  const r = await small.transaction((tx) => tx.query('SELECT 1 AS one'));
  assert.equal(r.rows[0].one, 1);
});

test('stats report pool usage, and close can be called twice', async () => {
  const s = db.stats();
  assert.ok(s.total >= 1 && s.waiting === 0);
  const extra = new Db(loadConfig());
  await extra.ping();
  await extra.close();
  await extra.close();
  await assert.rejects(extra.ping());
});
