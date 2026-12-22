// Tests for migrate.ts against a real PostgreSQL. A fake module registers made-up "widgets" migrations;
// the tests check they run once, in order, per tenant, and that a failed script leaves nothing behind.
// Later tests cover the safety nets: checksums, refusing a database newer than the code, duplicate registrations,
// the per-tenant lock, migrations being exempt from the statement time limit, and start-up skipping a broken tenant.
import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { after, test } from 'node:test';
import { loadConfig } from './config';
import { Db } from './db';
import { checksumOf, Migrator, registerTenantMigrations, replaceTenantMigrationsForTests as setMigrations } from './migrate';
import { uuid7 } from './ids';

const db = new Db(loadConfig());
const migrator = new Migrator(db);
const suffix = randomBytes(3).toString('hex');
const keyA = `mga${suffix}`;
const keyB = `mgb${suffix}`;
const keyC = `mgc${suffix}`;
const keyD = `mgd${suffix}`;
const keyE = `mge${suffix}`;
const keyF = `mgf${suffix}`;
const keyG = `mgg${suffix}`;
const many = ['h', 'i', 'j'].map((x) => `mg${x}${suffix}`);
const MODULE = `test-${suffix}`;

after(async () => {
  for (const key of [keyA, keyB, keyC, keyD, keyE, keyF, keyG, ...many]) await db.platformQuery(`DROP SCHEMA IF EXISTS "t_${key}" CASCADE`);
  await db.platformQuery('DELETE FROM platform.orgs WHERE org_key = ANY($1)', [[keyF, keyG]]);
  await db.close();
});

test('ensurePlatform can run repeatedly and at the same time', async () => {
  await Promise.all([migrator.ensurePlatform(), migrator.ensurePlatform(), migrator.ensurePlatform()]);
  const r = await db.platformQuery(`SELECT 1 FROM information_schema.schemata WHERE schema_name = 'platform'`);
  assert.equal(r.rowCount, 1);
});

test('ensureTenant applies a module migration once, in version order, and records it', async () => {
  setMigrations(MODULE, [
    { version: 2, sql: `ALTER TABLE widgets ADD COLUMN colour text` },
    { version: 1, sql: `CREATE TABLE widgets (id int)` },
  ]);
  await db.transaction((tx) => migrator.ensureTenant(tx, keyA));
  await db.transaction((tx) => migrator.ensureTenant(tx, keyA)); // second run must change nothing
  const cols = await db.platformQuery(
    `SELECT column_name FROM information_schema.columns WHERE table_schema = $1 AND table_name = 'widgets' ORDER BY column_name`,
    [`t_${keyA}`],
  );
  assert.deepEqual(cols.rows.map((r) => r.column_name), ['colour', 'id']);
  const applied = await db.platformQuery(`SELECT version FROM "t_${keyA}"._migrations WHERE module = $1 ORDER BY version`, [MODULE]);
  assert.deepEqual(applied.rows.map((r) => r.version), [1, 2]);
});

test('a later migration is applied to a tenant that already exists', async () => {
  setMigrations(MODULE, [
    { version: 1, sql: `CREATE TABLE widgets (id int)` },
    { version: 2, sql: `ALTER TABLE widgets ADD COLUMN colour text` },
    { version: 3, sql: `ALTER TABLE widgets ADD COLUMN size int` },
  ]);
  await db.transaction((tx) => migrator.ensureTenant(tx, keyA));
  const cols = await db.platformQuery(
    `SELECT column_name FROM information_schema.columns WHERE table_schema = $1 AND table_name = 'widgets'`,
    [`t_${keyA}`],
  );
  assert.ok(cols.rows.some((r) => r.column_name === 'size'));
});

test('each tenant gets its own copy of the tables', async () => {
  await db.transaction((tx) => migrator.ensureTenant(tx, keyB));
  await db.platformQuery(`INSERT INTO "t_${keyA}".widgets (id) VALUES (1)`);
  const b = await db.platformQuery(`SELECT count(*)::int AS n FROM "t_${keyB}".widgets`);
  assert.equal(b.rows[0].n, 0);
});

test('ensureTenant refuses a key that is not a plain identifier', async () => {
  for (const bad of ['a"; DROP SCHEMA platform; --', 'AB', 'a', '', 'has space']) {
    await assert.rejects(db.transaction((tx) => migrator.ensureTenant(tx, bad)), /invalid tenant/, bad);
  }
  const p = await db.platformQuery(`SELECT 1 FROM information_schema.schemata WHERE schema_name = 'platform'`);
  assert.equal(p.rowCount, 1);
});

test('a failing migration rolls back and is not recorded', async () => {
  setMigrations(MODULE, [{ version: 9, sql: `CREATE TABLE half (id int); SELECT * FROM no_such_table;` }]);
  await assert.rejects(db.transaction((tx) => migrator.ensureTenant(tx, keyB)));
  const t = await db.platformQuery(`SELECT 1 FROM information_schema.tables WHERE table_schema = $1 AND table_name = 'half'`, [`t_${keyB}`]);
  assert.equal(t.rowCount, 0);
  setMigrations(MODULE, []);
});

test('a module cannot register twice, and versions must be unique whole numbers of 1 or more', () => {
  const name = `dup-${suffix}`;
  registerTenantMigrations(name, [{ version: 1, sql: 'SELECT 1' }]);
  assert.throws(() => registerTenantMigrations(name, [{ version: 2, sql: 'SELECT 1' }]), /already registered/);
  assert.throws(() => setMigrations(`x-${suffix}`, [{ version: 1, sql: 'a' }, { version: 1, sql: 'b' }]), /appears twice/);
  assert.throws(() => setMigrations(`x-${suffix}`, [{ version: 0, sql: 'a' }]), /1 or more/);
  assert.throws(() => setMigrations(`x-${suffix}`, [{ version: 1.5, sql: 'a' }]), /whole number/);
  setMigrations(name, []);
});

test('an applied migration that was edited afterwards stops the tenant from migrating', async () => {
  setMigrations(MODULE, [{ version: 1, sql: `CREATE TABLE widgets (id int)` }]);
  await db.transaction((tx) => migrator.ensureTenant(tx, keyC));
  const stored = await db.platformQuery(`SELECT checksum FROM "t_${keyC}"._migrations WHERE module = $1`, [MODULE]);
  assert.equal(stored.rows[0].checksum, checksumOf(`CREATE TABLE widgets (id int)`));
  setMigrations(MODULE, [{ version: 1, sql: `CREATE TABLE widgets (id bigint)` }]);
  await assert.rejects(db.transaction((tx) => migrator.ensureTenant(tx, keyC)), /was changed after it was applied/);
});

test('a migration applied before checksums existed is trusted once and gets its checksum recorded', async () => {
  setMigrations(MODULE, [{ version: 1, sql: `CREATE TABLE widgets (id bigint)` }]);
  await db.platformQuery(`UPDATE "t_${keyC}"._migrations SET checksum = NULL WHERE module = $1`, [MODULE]);
  await db.transaction((tx) => migrator.ensureTenant(tx, keyC));
  const stored = await db.platformQuery(`SELECT checksum FROM "t_${keyC}"._migrations WHERE module = $1`, [MODULE]);
  assert.equal(stored.rows[0].checksum, checksumOf(`CREATE TABLE widgets (id bigint)`));
});

test('a tenant whose schema is newer than the code is refused', async () => {
  setMigrations(MODULE, [
    { version: 1, sql: `CREATE TABLE widgets (id bigint)` },
    { version: 2, sql: `ALTER TABLE widgets ADD COLUMN colour text` },
  ]);
  await db.transaction((tx) => migrator.ensureTenant(tx, keyC));
  // "Roll back" to an older release that only knows version 1.
  setMigrations(MODULE, [{ version: 1, sql: `CREATE TABLE widgets (id bigint)` }]);
  await assert.rejects(db.transaction((tx) => migrator.ensureTenant(tx, keyC)), /is at version 2 but this code only knows up to 1/);
});

test('each tenant has its own lock: one tenant being migrated does not block another', async () => {
  setMigrations(MODULE, [{ version: 1, sql: `CREATE TABLE widgets (id int)` }]);
  let releaseD!: () => void;
  const holdD = new Promise<void>((r) => (releaseD = r));
  // Someone else is migrating tenant D right now (they hold D's lock).
  const holder = db.transaction(async (tx) => {
    await tx.query('SELECT pg_advisory_xact_lock(7340002, hashtext($1))', [keyD]);
    await holdD;
  });
  await new Promise((r) => setTimeout(r, 100));
  let dDone = false;
  const migrateD = db.transaction((tx) => migrator.ensureTenant(tx, keyD)).then(() => (dDone = true));
  await db.transaction((tx) => migrator.ensureTenant(tx, keyE)); // finishes although D is locked
  await new Promise((r) => setTimeout(r, 200));
  assert.equal(dDone, false, 'tenant D waits for its own lock');
  releaseD();
  await holder;
  await migrateD;
  assert.equal(dDone, true);
});

test('migrations are not cut off by the normal statement time limit', async () => {
  const strict = new Db(loadConfig({ ...process.env, EURUS_CONTROL_DB_STATEMENT_TIMEOUT_MS: '200' }));
  try {
    await assert.rejects(strict.platformQuery('SELECT pg_sleep(0.5)'), /statement timeout/);
    setMigrations(MODULE, [{ version: 1, sql: `CREATE TABLE widgets (id int)` }, { version: 2, sql: `SELECT pg_sleep(0.5)` }]);
    await strict.transaction((tx) => new Migrator(strict).ensureTenant(tx, keyE));
  } finally {
    await strict.close();
  }
});

test('at start-up a tenant that fails to migrate is skipped and reported; the others are migrated', async () => {
  // The script fails only inside tenant G's schema, and does nothing visible elsewhere (other test files may have
  // tenants in this database at the same time, and they all pass through migrateAllTenants).
  setMigrations(MODULE, [
    {
      version: 1,
      sql: `DO $$ BEGIN IF current_schema() = 't_${keyG}' THEN RAISE EXCEPTION 'broken on purpose'; END IF; END $$`,
    },
  ]);
  await db.platformQuery('INSERT INTO platform.orgs (org_id, org_key, name) VALUES ($1, $2, $3), ($4, $5, $6)', [
    uuid7(), keyF, 'F', uuid7(), keyG, 'G',
  ]);
  const fresh = new Migrator(db);
  const result = await fresh.migrateAllTenants();
  assert.ok(result.failed >= 1);
  assert.equal(fresh.isUnavailable(keyG), true);
  assert.equal(fresh.isUnavailable(keyF), false);
  assert.match(fresh.failures()[keyG], /broken on purpose/);
  const f = await db.platformQuery(`SELECT 1 FROM "t_${keyF}"._migrations WHERE module = $1`, [MODULE]);
  assert.equal(f.rowCount, 1, 'tenant F was migrated although G failed');
  setMigrations(MODULE, []);
});

test('three tenants can be migrated at the same time, from empty, and a second run changes nothing', async () => {
  setMigrations(MODULE, [
    { version: 1, sql: `CREATE TABLE widgets (id int)` },
    { version: 2, sql: `ALTER TABLE widgets ADD COLUMN colour text` },
  ]);
  for (let run = 0; run < 2; run++) {
    await Promise.all(many.map((k) => db.transaction((tx) => migrator.ensureTenant(tx, k))));
  }
  for (const k of many) {
    const r = await db.platformQuery(`SELECT count(*)::int AS n FROM "t_${k}"._migrations WHERE module = $1`, [MODULE]);
    assert.equal(r.rows[0].n, 2, k);
  }
  setMigrations(MODULE, []);
});
