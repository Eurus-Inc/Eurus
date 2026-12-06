// Tests for migrate.ts against a real PostgreSQL. A fake module registers made-up "widgets" migrations;
// the tests check they run once, in order, per tenant, and that a failed script leaves nothing behind.
import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { after, test } from 'node:test';
import { loadConfig } from './config';
import { Db } from './db';
import { Migrator, registerTenantMigrations } from './migrate';

const db = new Db(loadConfig());
const migrator = new Migrator(db);
const suffix = randomBytes(3).toString('hex');
const keyA = `mga${suffix}`;
const keyB = `mgb${suffix}`;
const MODULE = `test-${suffix}`;

after(async () => {
  for (const key of [keyA, keyB]) await db.pool.query(`DROP SCHEMA IF EXISTS "t_${key}" CASCADE`);
  await db.onModuleDestroy();
});

test('ensurePlatform can run repeatedly and at the same time', async () => {
  await Promise.all([migrator.ensurePlatform(), migrator.ensurePlatform(), migrator.ensurePlatform()]);
  const r = await db.pool.query(`SELECT 1 FROM information_schema.schemata WHERE schema_name = 'platform'`);
  assert.equal(r.rowCount, 1);
});

test('ensureTenant applies a module migration once, in version order, and records it', async () => {
  registerTenantMigrations(MODULE, [
    { version: 2, sql: `ALTER TABLE widgets ADD COLUMN colour text` },
    { version: 1, sql: `CREATE TABLE widgets (id int)` },
  ]);
  await db.transaction((tx) => migrator.ensureTenant(tx, keyA));
  await db.transaction((tx) => migrator.ensureTenant(tx, keyA)); // second run must change nothing
  const cols = await db.pool.query(
    `SELECT column_name FROM information_schema.columns WHERE table_schema = $1 AND table_name = 'widgets' ORDER BY column_name`,
    [`t_${keyA}`],
  );
  assert.deepEqual(cols.rows.map((r) => r.column_name), ['colour', 'id']);
  const applied = await db.pool.query(`SELECT version FROM "t_${keyA}"._migrations WHERE module = $1 ORDER BY version`, [MODULE]);
  assert.deepEqual(applied.rows.map((r) => r.version), [1, 2]);
});

test('a later migration is applied to a tenant that already exists', async () => {
  registerTenantMigrations(MODULE, [
    { version: 1, sql: `CREATE TABLE widgets (id int)` },
    { version: 2, sql: `ALTER TABLE widgets ADD COLUMN colour text` },
    { version: 3, sql: `ALTER TABLE widgets ADD COLUMN size int` },
  ]);
  await db.transaction((tx) => migrator.ensureTenant(tx, keyA));
  const cols = await db.pool.query(
    `SELECT column_name FROM information_schema.columns WHERE table_schema = $1 AND table_name = 'widgets'`,
    [`t_${keyA}`],
  );
  assert.ok(cols.rows.some((r) => r.column_name === 'size'));
});

test('each tenant gets its own copy of the tables', async () => {
  await db.transaction((tx) => migrator.ensureTenant(tx, keyB));
  await db.pool.query(`INSERT INTO "t_${keyA}".widgets (id) VALUES (1)`);
  const b = await db.pool.query(`SELECT count(*)::int AS n FROM "t_${keyB}".widgets`);
  assert.equal(b.rows[0].n, 0);
});

test('ensureTenant refuses a key that is not a plain identifier', async () => {
  for (const bad of ['a"; DROP SCHEMA platform; --', 'AB', 'a', '', 'has space']) {
    await assert.rejects(db.transaction((tx) => migrator.ensureTenant(tx, bad)), /invalid tenant/, bad);
  }
  const p = await db.pool.query(`SELECT 1 FROM information_schema.schemata WHERE schema_name = 'platform'`);
  assert.equal(p.rowCount, 1);
});

test('a failing migration rolls back and is not recorded', async () => {
  registerTenantMigrations(MODULE, [{ version: 9, sql: `CREATE TABLE half (id int); SELECT * FROM no_such_table;` }]);
  await assert.rejects(db.transaction((tx) => migrator.ensureTenant(tx, keyB)));
  const t = await db.pool.query(`SELECT 1 FROM information_schema.tables WHERE table_schema = $1 AND table_name = 'half'`, [`t_${keyB}`]);
  assert.equal(t.rowCount, 0);
  registerTenantMigrations(MODULE, []);
});
