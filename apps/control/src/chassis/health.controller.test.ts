// Tests for health.controller.ts. The database is replaced by a stub that can be made to fail,
// because a real database cannot be switched off on demand inside a test.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { HealthController } from './health.controller';
import { Db } from './db';
import { Problem } from './problem';

const dbWith = (query: () => Promise<unknown>) => ({ pool: { query } }) as unknown as Db;

test('readiness is 503 with an Eurus code when the database does not answer', async () => {
  const health = new HealthController(dbWith(async () => { throw new Error('connection refused'); }));
  await assert.rejects(health.ready(), (e: unknown) => e instanceof Problem && e.getStatus() === 503 && e.code === 'EUR-API-0503');
});

test('readiness does not leak the database error text', async () => {
  const health = new HealthController(dbWith(async () => { throw new Error('password authentication failed for user eurus'); }));
  await assert.rejects(health.ready(), (e: unknown) => e instanceof Problem && !e.message.includes('password'));
});

test('readiness is ok when the database answers', async () => {
  const health = new HealthController(dbWith(async () => ({ rows: [{ '?column?': 1 }] })));
  const r = await health.ready();
  assert.equal(r.status, 'ok');
  assert.equal(r.app, 'eurus-control');
});

test('liveness does not touch the database', () => {
  const health = new HealthController(dbWith(async () => { throw new Error('must not be called'); }));
  assert.deepEqual(health.live(), { status: 'ok' });
});
