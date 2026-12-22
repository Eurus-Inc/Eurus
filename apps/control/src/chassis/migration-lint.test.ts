// Tests for migration-lint.ts: each rule catches its case, comments and strings are not mistaken for SQL, an opt-out
// needs a reason, and every migration the app really registers passes.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { lintMigration } from './migration-lint';
import { registeredTenantMigrations } from './migrate';
import '../modules'; // importing the modules registers their tenant migrations

const rules = (sql: string) => lintMigration(sql).map((p) => p.split(':')[0]);

test('safe additive scripts pass', () => {
  assert.deepEqual(lintMigration(`CREATE TABLE widgets (id uuid PRIMARY KEY); CREATE INDEX ix_w ON widgets (id);`), []);
  assert.deepEqual(lintMigration(`ALTER TABLE widgets ADD COLUMN colour text;`), []);
  assert.deepEqual(lintMigration(`CREATE TABLE b (a uuid REFERENCES widgets ON UPDATE CASCADE ON DELETE CASCADE);`), []);
  assert.deepEqual(lintMigration(`ALTER TABLE widgets DROP CONSTRAINT ck_x; ALTER TABLE widgets ALTER COLUMN c DROP NOT NULL;`), []);
});

test('each unsafe pattern is caught by its rule', () => {
  assert.deepEqual(rules(`UPDATE widgets SET colour = 'red';`), ['data-rewrite']);
  assert.deepEqual(rules(`DELETE FROM widgets WHERE id IS NULL;`), ['data-rewrite']);
  assert.deepEqual(rules(`ALTER TABLE widgets ALTER COLUMN id TYPE bigint;`), ['column-type']);
  assert.deepEqual(rules(`ALTER TABLE widgets ALTER COLUMN id SET DATA TYPE bigint;`), ['column-type']);
  assert.deepEqual(rules(`DROP TABLE widgets;`), ['destructive']);
  assert.deepEqual(rules(`ALTER TABLE widgets DROP COLUMN colour;`), ['destructive']);
  assert.deepEqual(rules(`ALTER TABLE widgets DROP colour;`), ['destructive']);
  assert.deepEqual(rules(`CREATE INDEX ix_old ON documents (title);`), ['index-existing-table']);
});

test('words inside comments and strings do not count', () => {
  assert.deepEqual(lintMigration(`-- we never UPDATE here\nCREATE TABLE notes (body text DEFAULT 'DROP TABLE x; UPDATE y');`), []);
});

test('an opt-out works only with a reason', () => {
  assert.deepEqual(lintMigration(`-- migration-lint: allow data-rewrite because the table is new in this release and empty\nUPDATE w SET a = 1;`), []);
  assert.deepEqual(rules(`-- migration-lint: allow data-rewrite\nUPDATE w SET a = 1;`), ['data-rewrite']);
});

test('every registered tenant migration passes the lint', () => {
  const all = [...registeredTenantMigrations()];
  assert.ok(all.length > 0);
  for (const [module, list] of all) {
    for (const m of list) assert.deepEqual(lintMigration(m.sql), [], `${module} v${m.version}`);
  }
});
