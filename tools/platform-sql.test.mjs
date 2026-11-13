// The platform tables are created by both apps (so either can start first). This fails if the two copies drift.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const normalise = (sql) => sql.replace(/\s+/g, ' ').replace(/\( /g, '(').replace(/ \)/g, ')').trim();

test('control and ai create identical platform tables', () => {
  const ts = readFileSync(new URL('../apps/control/src/chassis/migrate.ts', import.meta.url), 'utf8');
  const py = readFileSync(new URL('../apps/ai/eurus_ai/chassis/platform_sql.py', import.meta.url), 'utf8');
  const fromTs = /const PLATFORM_SQL = `([\s\S]*?)`;/.exec(ts)?.[1];
  const fromPy = /PLATFORM_SQL = """([\s\S]*?)"""/.exec(py)?.[1];
  assert.ok(fromTs && fromPy, 'could not find both SQL blocks');
  assert.equal(normalise(fromTs), normalise(fromPy));
});
